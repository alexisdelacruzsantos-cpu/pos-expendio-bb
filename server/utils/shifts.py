"""Reglas de duración y cierre automático de turnos de caja.

Un turno nunca debe superar el final del día (23:59:59) ni las 12 horas de
trabajo. Los turnos que se quedaron abiertos se cierran automáticamente al
detectar el vencimiento (en cada petición de caja y al arrancar el servidor).
"""

from datetime import datetime, time, timedelta

MAX_SHIFT_HOURS = 12
DAY_END_TIME = time(23, 59, 59)


def parse_local_dt(value):
    """Convierte un timestamp local de SQLite (texto o datetime) a datetime naive."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, microsecond=0)
    if not value:
        return None
    text = str(value).strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(text, fmt).replace(microsecond=0)
        except ValueError:
            continue
    return None


def _fmt(dt):
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def shift_limits(open_dt):
    """Devuelve (deadline, motivo) para un turno abierto en `open_dt`."""
    day_end = datetime.combine(open_dt.date(), DAY_END_TIME)
    hard_limit = open_dt + timedelta(hours=MAX_SHIFT_HOURS)
    if day_end <= hard_limit:
        return day_end, 'fin del día (23:59)'
    return hard_limit, f'límite de {MAX_SHIFT_HOURS} horas'


def stats_for_register(db, register):
    """Totales de ventas/devoluciones de un turno abierto."""
    if not register:
        return {
            'sales_total': 0,
            'sales_count': 0,
            'cash_total': 0,
            'card_total': 0,
            'mixed_total': 0,
            'returns_total': 0,
        }
    register_id = register['id']
    totals = db.fetch_one('''
        SELECT
            COALESCE(SUM(total), 0) as sales_total,
            COALESCE(SUM(CASE WHEN status != 'cancelled' AND status != 'returned' THEN 1 ELSE 0 END), 0) as sales_count,
            COALESCE(SUM(CASE WHEN payment_method = 'cash' THEN total ELSE 0 END), 0) as cash_total,
            COALESCE(SUM(CASE WHEN payment_method = 'card' THEN total ELSE 0 END), 0) as card_total,
            COALESCE(SUM(CASE WHEN payment_method = 'mixed' THEN total ELSE 0 END), 0) as mixed_total
        FROM sales
        WHERE cash_register_id = ? AND closed = 0
    ''', (register_id,))
    returns = db.fetch_one('''
        SELECT
            COALESCE(SUM(amount), 0) as returns_total,
            COALESCE(SUM(CASE WHEN refund_method = 'cash' THEN amount ELSE 0 END), 0) as cash_returns,
            COALESCE(SUM(CASE WHEN refund_method = 'card' THEN amount ELSE 0 END), 0) as card_returns,
            COALESCE(SUM(CASE WHEN refund_method = 'mixed' THEN amount ELSE 0 END), 0) as mixed_returns
        FROM returns
        WHERE cash_register_id = ?
    ''', (register_id,))
    returns_total = float(returns['returns_total'] or 0)
    return {
        'sales_total': round(float(totals['sales_total'] or 0) - returns_total, 2),
        'sales_count': int(totals['sales_count'] or 0),
        'cash_total': round(float(totals['cash_total'] or 0) - float(returns['cash_returns'] or 0), 2),
        'card_total': round(float(totals['card_total'] or 0) - float(returns['card_returns'] or 0), 2),
        'mixed_total': round(float(totals['mixed_total'] or 0) - float(returns['mixed_returns'] or 0), 2),
        'returns_total': round(returns_total, 2),
    }


def _append_note(notes, tag):
    notes = (notes or '').strip()
    if tag in notes:
        return notes
    return f'{notes} | {tag}' if notes else tag


_history_corrected = False


def correct_shift_history(db):
    """Ajusta cierres históricos que excedan el límite del turno.

    Los turnos ya cerrados con duración mayor a la permitida se recortan a su
    deadline (fin del día o 12 h). Idempotente: se ejecuta una vez por proceso.
    """
    global _history_corrected
    if _history_corrected:
        return []

    try:
        rows = db.fetch_all('''
            SELECT id, open_date, close_date, notes
            FROM cash_registers
            WHERE status != 'open' AND close_date IS NOT NULL
        ''')
    except Exception:
        return []

    updates = []
    for row in rows:
        open_dt = parse_local_dt(row['open_date'])
        close_dt = parse_local_dt(row['close_date'])
        if not open_dt or not close_dt:
            continue
        deadline, _ = shift_limits(open_dt)
        if close_dt > deadline:
            updates.append((row, deadline))

    corrected = []
    if updates:
        try:
            with db.write():
                for row, deadline in updates:
                    notes = _append_note(row['notes'], 'Corrección: cierre ajustado al límite del turno')
                    db.execute(
                        'UPDATE cash_registers SET close_date = ?, notes = ? WHERE id = ?',
                        (_fmt(deadline), notes, row['id'])
                    )
                    corrected.append(row['id'])
        except Exception as e:
            print(f'shift history correction error: {e}')

    _history_corrected = True
    return corrected


def auto_close_stale_shifts(db, now=None):
    """Cierra turnos vencidos (fin del día / 12 h) y turnos duplicados.

    Devuelve la lista de turnos cerrados por esta rutina. Es idempotente y no
    depende de que el usuario cierre manualmente el turno.
    """
    current = (now or datetime.now()).replace(tzinfo=None, microsecond=0)

    # Corrección única de cierres históricos demasiado largos.
    correct_shift_history(db)

    try:
        open_rows = db.fetch_all(
            "SELECT * FROM cash_registers WHERE status = 'open' ORDER BY open_date ASC, id ASC"
        )
    except Exception:
        return []

    if not open_rows:
        return []

    def _key(row):
        return (parse_local_dt(row['open_date']) or datetime.min, row['id'] or 0)

    newest = max(open_rows, key=_key)

    plans = []
    for row in open_rows:
        open_dt = parse_local_dt(row['open_date'])
        if not open_dt:
            continue
        deadline, reason = shift_limits(open_dt)
        expired = current >= deadline
        duplicate = row['id'] != newest['id']
        if not expired and not duplicate:
            continue
        plans.append((row, deadline, reason, expired))

    if not plans:
        return []

    closed = []
    try:
        with db.write():
            for row, deadline, reason, expired in plans:
                fresh = db.fetch_one(
                    "SELECT * FROM cash_registers WHERE id = ? AND status = 'open'",
                    (row['id'],)
                )
                if not fresh:
                    continue

                close_dt = deadline if expired else current
                stats = stats_for_register(db, fresh)
                expected = float(fresh['opening_amount'] or 0) + stats['cash_total']

                tag_reason = reason if expired else 'turno duplicado'
                notes = _append_note(fresh['notes'], f'Cierre automático: {tag_reason}')

                db.execute('''
                    UPDATE cash_registers
                    SET close_date = ?,
                        total_sales = ?,
                        total_cash = ?,
                        total_card = ?,
                        expected_amount = ?,
                        counted_amount = ?,
                        difference = ?,
                        notes = ?,
                        status = 'closed'
                    WHERE id = ? AND status = 'open'
                ''', (
                    _fmt(close_dt),
                    stats['sales_total'],
                    stats['cash_total'],
                    stats['card_total'],
                    round(expected, 2),
                    round(expected, 2),
                    0,
                    notes,
                    fresh['id'],
                ))
                db.execute(
                    'UPDATE sales SET closed = 1 WHERE cash_register_id = ? AND closed = 0',
                    (fresh['id'],)
                )

                owner_id = fresh['user_id']
                if owner_id:
                    try:
                        db.execute('''
                            INSERT INTO shift_actions
                                (register_id, actor_user_id, owner_user_id, action, reason)
                            VALUES (?, ?, ?, 'auto_close', ?)
                        ''', (fresh['id'], owner_id, owner_id, f'Cierre automático: {tag_reason}'))
                    except Exception as e:
                        print(f'shift_actions auto_close log error: {e}')

                closed.append({
                    'id': fresh['id'],
                    'close_date': _fmt(close_dt),
                    'reason': tag_reason,
                })
    except Exception as e:
        print(f'auto_close_stale_shifts error: {e}')

    return closed
