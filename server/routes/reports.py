from flask import Blueprint, request, jsonify
# pyrefly: ignore [missing-import]
from flask_jwt_extended import jwt_required
import sys
import os
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from config import get_db_path
from utils.database import Database
from utils.permissions import is_admin

reports_bp = Blueprint('reports', __name__)

# Mermas: no hay tabla propia, se derivan de los movimientos negativos.
LOSS_MOVEMENT_TYPES = ('adjustment', 'shrinkage', 'loss')
LOSSES_RESET_KEY = 'losses_reset_from'

@reports_bp.route('/expiry-alert', methods=['GET'])
@jwt_required()
def expiry_alert():
    try:
        db = Database(get_db_path())
        days = request.args.get('days', 30)
        
        lots = db.fetch_all('''
            SELECT l.*, p.name as product_name, p.barcode, c.name as category_name
            FROM lots l
            JOIN products p ON l.product_id = p.id
            LEFT JOIN categories c ON p.category_id = c.id
            WHERE l.current_quantity > 0
            AND DATE(l.expiry_date) BETWEEN DATE('now') AND DATE('now', '+' || ? || ' days')
            ORDER BY l.expiry_date ASC
        ''', (days,))
        
        expired = db.fetch_all('''
            SELECT l.*, p.name as product_name, p.barcode
            FROM lots l
            JOIN products p ON l.product_id = p.id
            WHERE l.current_quantity > 0
            AND DATE(l.expiry_date) < DATE('now')
            ORDER BY l.expiry_date ASC
        ''')
        
        return jsonify({
            'expiring_soon': [dict(l) for l in lots],
            'expired': [dict(e) for e in expired]
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@reports_bp.route('/low-stock', methods=['GET'])
@jwt_required()
def low_stock_legacy():
    try:
        db = Database(get_db_path())

        products = db.fetch_all('''
            SELECT p.*, c.name as category_name,
                   COALESCE(SUM(l.current_quantity), 0) as total_stock
            FROM products p
            LEFT JOIN categories c ON p.category_id = c.id
            LEFT JOIN lots l ON p.id = l.product_id
            WHERE p.active = 1
            GROUP BY p.id
            HAVING total_stock = 0
            ORDER BY p.name ASC
        ''')

        return jsonify([dict(p) for p in products]), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500

@reports_bp.route('/sales-summary', methods=['GET'])
@jwt_required()
def sales_summary():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        date_from = request.args.get('date_from')
        date_to = request.args.get('date_to')
        
        query = '''
            SELECT 
                DATE(sale_date) as date,
                COUNT(*) as total_sales,
                SUM(total) as total_amount,
                SUM(CASE WHEN payment_method = 'cash' THEN total ELSE 0 END) as cash_amount,
                SUM(CASE WHEN payment_method = 'card' THEN total ELSE 0 END) as card_amount
            FROM sales
            WHERE status = 'active'
        '''
        params = []
        
        if date_from:
            query += ' AND sale_date >= ?'
            params.append(date_from)
        
        if date_to:
            query += ' AND sale_date <= ?'
            params.append(date_to)
        
        query += ' GROUP BY DATE(sale_date) ORDER BY date DESC'
        
        summary = db.fetch_all(query, params)
        
        total_query = '''
            SELECT COUNT(*) as total_sales, COALESCE(SUM(total), 0) as total_amount
            FROM sales
            WHERE status = 'active'
        '''
        total_params = []
        
        if date_from:
            total_query += ' AND sale_date >= ?'
            total_params.append(date_from)
        
        if date_to:
            total_query += ' AND sale_date <= ?'
            total_params.append(date_to)
        
        total = db.fetch_one(total_query, total_params)
        
        return jsonify({
            'summary': [dict(s) for s in summary],
            'total_sales': total['total_sales'],
            'total_amount': total['total_amount']
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@reports_bp.route('/top-products', methods=['GET'])
@jwt_required()
def top_products():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        date_from = request.args.get('date_from')
        date_to = request.args.get('date_to')
        limit = request.args.get('limit', 10)
        
        query = '''
            SELECT p.name, p.barcode, SUM(si.quantity) as total_sold,
                   SUM(si.total) as total_revenue
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            WHERE s.status = 'active'
        '''
        params = []
        
        if date_from:
            query += ' AND s.sale_date >= ?'
            params.append(date_from)
        
        if date_to:
            query += ' AND s.sale_date <= ?'
            params.append(date_to)
        
        query += ' GROUP BY p.id ORDER BY total_sold DESC LIMIT ?'
        params.append(int(limit))
        
        products = db.fetch_all(query, params)
        
        return jsonify([dict(p) for p in products]), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@reports_bp.route('/inventory-value', methods=['GET'])
@jwt_required()
def inventory_value():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        value = db.fetch_all('''
            SELECT p.name, p.barcode, 
                   (COALESCE(SUM(l.current_quantity), 0) + COALESCE(p.stock, 0)) as quantity,
                   p.cost,
                   ((COALESCE(SUM(l.current_quantity), 0) + COALESCE(p.stock, 0)) * p.cost) as total_value
            FROM products p
            LEFT JOIN lots l ON p.id = l.product_id AND l.current_quantity > 0
            WHERE p.active = 1
            GROUP BY p.id
            ORDER BY total_value DESC
        ''')
        
        total = db.fetch_one('''
            SELECT COALESCE(SUM((COALESCE(p.stock, 0) + COALESCE(l.current_quantity, 0)) * COALESCE(p.cost, 0)), 0) as total_value
            FROM products p
            LEFT JOIN lots l ON p.id = l.product_id AND l.current_quantity > 0
            WHERE p.active = 1
        ''')

        return jsonify({
            'items': [dict(v) for v in value],
            'total_value': total['total_value']
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/top-selling', methods=['GET'])
@jwt_required()
def top_selling():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        limit = int(request.args.get('limit', 10))

        products = db.fetch_all('''
            SELECT p.name, p.barcode, SUM(si.quantity) as total_qty,
                   SUM(si.total) as total_revenue
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            WHERE s.status = 'active'
            GROUP BY p.id
            ORDER BY total_qty DESC
            LIMIT ?
        ''', (limit,))

        return jsonify([dict(p) for p in products]), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/expiring-soon', methods=['GET'])
@jwt_required()
def expiring_soon():
    try:
        db = Database(get_db_path())
        days = int(request.args.get('days', 30))

        lots = db.fetch_all('''
            SELECT l.id, l.batch_number, l.expiry_date, l.current_quantity,
                   p.name, p.barcode, p.price, p.cost,
                   c.name as category_name
            FROM lots l
            JOIN products p ON l.product_id = p.id
            LEFT JOIN categories c ON p.category_id = c.id
            WHERE l.current_quantity > 0
            AND DATE(l.expiry_date) <= DATE('now', '+' || ? || ' days')
            ORDER BY l.expiry_date ASC
        ''', (days,))

        from datetime import date, datetime, timedelta
        today = date.today()
        result = []
        for l in lots:
            d = dict(l)
            expiry = d.get('expiry_date')
            try:
                if isinstance(expiry, str):
                    expiry = datetime.strptime(expiry[:10], '%Y-%m-%d').date()
                d['days_left'] = (expiry - today).days
            except Exception:
                d['days_left'] = None
            result.append(d)

        return jsonify(result), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/value-by-category', methods=['GET'])
@jwt_required()
def value_by_category():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())

        cats = db.fetch_all('''
            SELECT COALESCE(c.name, 'Sin categoría') as category_name,
                   COALESCE(sub.category_id, 0) as category_id,
                   COALESCE(SUM(sub.effective_stock * sub.cost), 0) as value,
                   COALESCE(SUM(sub.effective_stock * (sub.price - sub.cost)), 0) as profit,
                   COUNT(sub.id) as product_count,
                   COALESCE(SUM(sub.effective_stock), 0) as total_units
            FROM (
                SELECT p.id, p.category_id, COALESCE(p.cost, 0) as cost,
                       COALESCE(p.price, 0) as price,
                       (COALESCE(SUM(l.current_quantity), 0) + COALESCE(p.stock, 0)) as effective_stock
                FROM products p
                LEFT JOIN lots l ON p.id = l.product_id AND l.current_quantity > 0
                WHERE p.active = 1
                GROUP BY p.id
            ) sub
            LEFT JOIN categories c ON sub.category_id = c.id
            GROUP BY sub.category_id
            ORDER BY value DESC
        ''')

        return jsonify([dict(c) for c in cats]), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/low-stock-detail', methods=['GET'])
@jwt_required()
def low_stock_detail():
    try:
        db = Database(get_db_path())
        threshold = int(request.args.get('threshold', 10))

        products = db.fetch_all('''
            SELECT p.id, p.name, p.barcode, p.price, p.cost,
                   c.name as category_name,
                   (COALESCE(SUM(l.current_quantity), 0) + p.stock) as effective_stock
            FROM products p
            LEFT JOIN categories c ON p.category_id = c.id
            LEFT JOIN lots l ON p.id = l.product_id
            WHERE p.active = 1
            GROUP BY p.id
            HAVING effective_stock <= ?
            ORDER BY effective_stock ASC
        ''', (threshold,))

        return jsonify([dict(p) for p in products]), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _losses_reset_from(db):
    """Marca de reinicio del apartado de mermas ('' si nunca se reinició)."""
    row = db.fetch_one('SELECT value FROM settings WHERE key = ?', (LOSSES_RESET_KEY,))
    return (row[0] if row else '') or ''


@reports_bp.route('/losses-by-product', methods=['GET'])
@jwt_required()
def losses_by_product():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        limit = int(request.args.get('limit', 10))
        date_from = request.args.get('date_from')
        date_to = request.args.get('date_to')
        reset_from = _losses_reset_from(db)

        clauses = ['p.active = 1']
        params = []
        if date_from:
            clauses.append('DATE(im.created_at) >= DATE(?)')
            params.append(date_from)
        if reset_from:
            clauses.append('im.created_at >= ?')
            params.append(reset_from)
        if date_to:
            clauses.append('DATE(im.created_at) <= DATE(?)')
            params.append(date_to)

        placeholders = ','.join('?' for _ in LOSS_MOVEMENT_TYPES)
        movements = db.fetch_all(f'''
            SELECT p.id, p.name, p.barcode,
                   SUM(CASE WHEN im.movement_type IN ({placeholders})
                              AND im.quantity < 0 THEN ABS(im.quantity) * p.cost ELSE 0 END) as total_loss,
                   SUM(CASE WHEN im.movement_type IN ({placeholders})
                              AND im.quantity < 0 THEN ABS(im.quantity) ELSE 0 END) as total_units_loss
            FROM inventory_movements im
            JOIN products p ON im.product_id = p.id
            WHERE {' AND '.join(clauses)}
            GROUP BY p.id
            HAVING total_loss > 0
            ORDER BY total_loss DESC
            LIMIT ?
        ''', (*LOSS_MOVEMENT_TYPES, *LOSS_MOVEMENT_TYPES, *params, limit))

        hidden = db.fetch_one(f'''
            SELECT COUNT(*)
            FROM inventory_movements im
            JOIN products p ON im.product_id = p.id
            WHERE p.active = 1 AND im.movement_type IN ({placeholders})
              AND im.quantity < 0 AND im.created_at < ?
        ''', (*LOSS_MOVEMENT_TYPES, reset_from))[0] if reset_from else 0

        return jsonify({
            'items': [dict(m) for m in movements],
            'reset_from': reset_from or None,
            'hidden_records': hidden,
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/losses/reset', methods=['POST'])
@jwt_required()
def reset_losses():
    """Marca el inicio de un nuevo periodo de mermas (no borra movimientos)."""
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        data = request.get_json(silent=True) or {}
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        previous = _losses_reset_from(db)

        if data.get('undo'):
            with db.write():
                db.execute('DELETE FROM settings WHERE key = ?', (LOSSES_RESET_KEY,))
            return jsonify({
                'message': 'Reinicio de mermas deshecho: se muestran todas las mermas',
                'reset_from': None,
                'previous': previous or None,
            }), 200

        placeholders = ','.join('?' for _ in LOSS_MOVEMENT_TYPES)
        hidden = db.fetch_one(f'''
            SELECT COUNT(*) FROM inventory_movements im
            JOIN products p ON im.product_id = p.id
            WHERE p.active = 1 AND im.movement_type IN ({placeholders})
              AND im.quantity < 0 AND im.created_at < ?
        ''', (*LOSS_MOVEMENT_TYPES, now))[0]

        with db.write():
            db.execute('''
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
            ''', (LOSSES_RESET_KEY, now))

        return jsonify({
            'message': 'Mermas reiniciadas: el reporte inicia en este momento',
            'reset_from': now,
            'hidden_records': hidden,
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@reports_bp.route('/sales', methods=['GET'])
@jwt_required()
def sales_report():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        date_from = request.args.get('date_from')
        date_to = request.args.get('date_to')
        limit = int(request.args.get('limit', 10))

        where = ' WHERE s.status = \'active\''
        params = []
        if date_from:
            where += ' AND DATE(sale_date) >= ?'
            params.append(date_from)
        if date_to:
            where += ' AND DATE(sale_date) <= ?'
            params.append(date_to)

        department = request.args.get('department')
        if department and department.strip():
            department = department.strip()
            where += '''
                AND EXISTS (SELECT 1 FROM sale_items si_d
                            JOIN products p_d ON si_d.product_id = p_d.id
                            LEFT JOIN categories c_d ON p_d.category_id = c_d.id
                            WHERE si_d.sale_id = s.id
                              AND COALESCE(c_d.name, 'Sin categoría') = ?)
            '''
            params.append(department)

        summary = db.fetch_one(f'''
            SELECT COUNT(*) as sales,
                   COALESCE(SUM(total), 0) as total,
                   COALESCE(AVG(total), 0) as avg_ticket,
                   COALESCE(MAX(total), 0) as max_ticket
            FROM sales s
            {where}
        ''', params)

        units_row = db.fetch_one(f'''
            SELECT COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
                   COALESCE(SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)), 0) as cost
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            {where}
            AND si.quantity > COALESCE(si.returned_quantity, 0)
        ''', params)

        payments = db.fetch_all(f'''
            SELECT payment_method, COUNT(*) as count, COALESCE(SUM(total), 0) as amount
            FROM sales s
            {where}
            GROUP BY payment_method
            ORDER BY amount DESC
        ''', params)

        cashiers = db.fetch_all(f'''
            SELECT COALESCE(cashier_id, 0) as cashier_id,
                   COALESCE(NULLIF(TRIM(cashier_name), ''), 'Sin asignar') as cashier_name,
                   COUNT(*) as sales,
                   COALESCE(SUM(total), 0) as amount
            FROM sales s
            {where}
            GROUP BY cashier_id, cashier_name
            ORDER BY amount DESC
        ''', params)

        top_products = [dict(t) for t in db.fetch_all(f'''
            SELECT p.name, p.barcode, c.name as category_name,
                   SUM(si.quantity - COALESCE(si.returned_quantity, 0)) as quantity,
                   SUM(CASE WHEN si.quantity > 0
                       THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                       ELSE 0 END) as revenue,
                   SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)) as cost
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            LEFT JOIN categories c ON p.category_id = c.id
            {where}
            AND si.quantity > COALESCE(si.returned_quantity, 0)
            GROUP BY p.id
            ORDER BY quantity DESC
            LIMIT ?
        ''', params + [limit])]

        for t in top_products:
            t['revenue'] = round(float(t['revenue'] or 0), 2)
            t['cost'] = round(float(t['cost'] or 0), 2)
            t['profit'] = round(t['revenue'] - t['cost'], 2)

        total_amount = float(summary['total'] or 0)
        total_cost = float(units_row['cost'] or 0)

        by_department = [dict(d) for d in db.fetch_all(f'''
            SELECT COALESCE(c.name, 'Sin categoría') as department,
                   COUNT(DISTINCT s.id) as sales,
                   COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
                   COALESCE(SUM(CASE WHEN si.quantity > 0
                       THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                       ELSE 0 END), 0) as revenue,
                   COALESCE(SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)), 0) as cost
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            LEFT JOIN categories c ON p.category_id = c.id
            {where}
            AND si.quantity > COALESCE(si.returned_quantity, 0)
            GROUP BY COALESCE(c.id, 0), COALESCE(c.name, 'Sin categoría')
            ORDER BY revenue DESC
        ''', params)]

        for d in by_department:
            d['revenue'] = round(float(d['revenue'] or 0), 2)
            d['cost'] = round(float(d['cost'] or 0), 2)
            d['profit'] = round(d['revenue'] - d['cost'], 2)

        by_day = [dict(d) for d in db.fetch_all(f'''
            SELECT DATE(s.sale_date) as day,
                   COUNT(DISTINCT s.id) as sales,
                   COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
                   COALESCE(SUM(si.total), 0) as total
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            {where}
            GROUP BY DATE(s.sale_date)
            ORDER BY day
        ''', params)]

        for d in by_day:
            d['total'] = round(float(d['total'] or 0), 2)
            d['units'] = int(d['units'] or 0)
            d['sales'] = int(d['sales'] or 0)

        return jsonify({
            'summary': {
                'sales': summary['sales'],
                'total': round(total_amount, 2),
                'avg_ticket': round(float(summary['avg_ticket'] or 0), 2),
                'max_ticket': round(float(summary['max_ticket'] or 0), 2),
                'units': int(units_row['units'] or 0),
                'profit': round(total_amount - total_cost, 2),
                'margin_pct': round((total_amount - total_cost) / total_amount * 100, 2) if total_amount else 0
            },
            'payments': [dict(p) for p in payments],
            'cashiers': [dict(c) for c in cashiers],
            'top_products': top_products,
            'by_department': by_department,
            'by_day': by_day
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500



def _parse_date_arg(value):
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d').date()
    except Exception:
        return None


def _prev_period(date_from, date_to):
    dfrom = _parse_date_arg(date_from)
    dto = _parse_date_arg(date_to)
    if not dfrom or not dto or dto < dfrom:
        return None, None
    days = (dto - dfrom).days + 1
    prev_end = dfrom.fromordinal(dfrom.toordinal() - 1)
    prev_start = prev_end.fromordinal(prev_end.toordinal() - (days - 1))
    return prev_start.strftime('%Y-%m-%d'), prev_end.strftime('%Y-%m-%d')


def _product_stats_payload(db, date_from, date_to, category_id, limit):
    where = " WHERE s.status = 'active'"
    params = []
    if date_from:
        where += ' AND DATE(s.sale_date) >= ?'
        params.append(date_from)
    if date_to:
        where += ' AND DATE(s.sale_date) <= ?'
        params.append(date_to)

    cat_where = ''
    cat_params = []
    category_name = None
    if category_id:
        cat_where = ' AND p.category_id = ?'
        cat_params.append(category_id)
        cat_row = db.fetch_one('SELECT id, name FROM categories WHERE id = ?', (category_id,))
        if cat_row:
            category_name = cat_row['name']

    summary = db.fetch_one(f'''
        SELECT COUNT(*) as sales,
               COALESCE(AVG(t.total), 0) as avg_ticket,
               COALESCE(MAX(t.total), 0) as max_ticket
        FROM (
            SELECT DISTINCT s.id, s.total
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            {where}
            {cat_where}
            AND si.quantity > COALESCE(si.returned_quantity, 0)
        ) t
    ''', params + cat_params)

    units_row = db.fetch_one(f'''
        SELECT COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
               COALESCE(SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)), 0) as cost,
               COALESCE(SUM(CASE WHEN si.quantity > 0
                   THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                   ELSE 0 END), 0) as revenue
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.id
        JOIN products p ON si.product_id = p.id
        {where}
        {cat_where}
        AND si.quantity > COALESCE(si.returned_quantity, 0)
    ''', params + cat_params)

    total_revenue = float(units_row['revenue'] or 0)
    total_cost = float(units_row['cost'] or 0)
    total_units = float(units_row['units'] or 0)

    def _rows(order_sql):
        rows = db.fetch_all(f'''
            SELECT p.id as product_id, p.name, p.barcode,
                   COALESCE(c.name, 'Sin categoría') as category_name,
                   p.category_id,
                   SUM(si.quantity - COALESCE(si.returned_quantity, 0)) as quantity,
                   SUM(CASE WHEN si.quantity > 0
                       THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                       ELSE 0 END) as revenue,
                   SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)) as cost
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            JOIN products p ON si.product_id = p.id
            LEFT JOIN categories c ON p.category_id = c.id
            {where}
            {cat_where}
            AND si.quantity > COALESCE(si.returned_quantity, 0)
            GROUP BY p.id
            {order_sql}
            LIMIT ?
        ''', params + cat_params + [limit])
        result = []
        for r in rows:
            d = dict(r)
            d['quantity'] = round(float(d['quantity'] or 0), 2)
            d['revenue'] = round(float(d['revenue'] or 0), 2)
            d['cost'] = round(float(d['cost'] or 0), 2)
            d['profit'] = round(d['revenue'] - d['cost'], 2)
            d['margin_pct'] = round((d['profit'] / d['revenue'] * 100), 2) if d['revenue'] else 0
            d['share_pct'] = round((d['revenue'] / total_revenue * 100), 2) if total_revenue else 0
            result.append(d)
        return result

    top_by_units = _rows('ORDER BY quantity DESC, revenue DESC')
    top_by_revenue = _rows('ORDER BY revenue DESC, quantity DESC')
    top_by_profit = _rows('ORDER BY (SUM(CASE WHEN si.quantity > 0 THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity) ELSE 0 END) - SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0))) DESC, revenue DESC')

    by_category = [dict(r) for r in db.fetch_all(f'''
        SELECT COALESCE(c.id, 0) as category_id,
               COALESCE(c.name, 'Sin categoría') as category_name,
               COUNT(DISTINCT s.id) as sales,
               COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
               COALESCE(SUM(CASE WHEN si.quantity > 0
                   THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                   ELSE 0 END), 0) as revenue,
               COALESCE(SUM((si.quantity - COALESCE(si.returned_quantity, 0)) * COALESCE(p.cost, 0)), 0) as cost
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.id
        JOIN products p ON si.product_id = p.id
        LEFT JOIN categories c ON p.category_id = c.id
        {where}
        {"" if not category_id else " AND p.category_id = ?"}
        AND si.quantity > COALESCE(si.returned_quantity, 0)
        GROUP BY COALESCE(c.id, 0), COALESCE(c.name, 'Sin categoría')
        ORDER BY revenue DESC
    ''', params + ([category_id] if category_id else []))]
    for r in by_category:
        r['units'] = round(float(r['units'] or 0), 2)
        r['revenue'] = round(float(r['revenue'] or 0), 2)
        r['cost'] = round(float(r['cost'] or 0), 2)
        r['profit'] = round(r['revenue'] - r['cost'], 2)
        r['share_pct'] = round((r['revenue'] / total_revenue * 100), 2) if total_revenue else 0

    by_hour = [dict(r) for r in db.fetch_all(f'''
        SELECT CAST(strftime('%H', s.sale_date) AS INTEGER) as hour,
               COUNT(DISTINCT s.id) as sales,
               COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
               COALESCE(SUM(CASE WHEN si.quantity > 0
                   THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                   ELSE 0 END), 0) as revenue
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.id
        JOIN products p ON si.product_id = p.id
        {where}
        {cat_where}
        AND si.quantity > COALESCE(si.returned_quantity, 0)
        GROUP BY strftime('%H', s.sale_date)
        ORDER BY hour ASC
    ''', params + cat_params)]
    for r in by_hour:
        r['units'] = round(float(r['units'] or 0), 2)
        r['revenue'] = round(float(r['revenue'] or 0), 2)

    by_weekday = [dict(r) for r in db.fetch_all(f'''
        SELECT CAST(strftime('%w', s.sale_date) AS INTEGER) as weekday,
               COUNT(DISTINCT s.id) as sales,
               COALESCE(SUM(si.quantity - COALESCE(si.returned_quantity, 0)), 0) as units,
               COALESCE(SUM(CASE WHEN si.quantity > 0
                   THEN si.total * ((si.quantity - COALESCE(si.returned_quantity, 0)) / si.quantity)
                   ELSE 0 END), 0) as revenue
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.id
        JOIN products p ON si.product_id = p.id
        {where}
        {cat_where}
        AND si.quantity > COALESCE(si.returned_quantity, 0)
        GROUP BY strftime('%w', s.sale_date)
        ORDER BY weekday ASC
    ''', params + cat_params)]
    weekday_names = {0: 'Domingo', 1: 'Lunes', 2: 'Martes', 3: 'Miércoles', 4: 'Jueves', 5: 'Viernes', 6: 'Sábado'}
    for r in by_weekday:
        r['name'] = weekday_names.get(int(r['weekday']), str(r['weekday']))
        r['units'] = round(float(r['units'] or 0), 2)
        r['revenue'] = round(float(r['revenue'] or 0), 2)

    slow_movers = [dict(r) for r in db.fetch_all(f'''
        SELECT p.id as product_id, p.name, p.barcode,
               COALESCE(c.name, 'Sin categoría') as category_name,
               COALESCE(SUM(l.current_quantity), 0) + COALESCE(p.stock, 0) as stock
        FROM products p
        LEFT JOIN categories c ON p.category_id = c.id
        LEFT JOIN lots l ON p.id = l.product_id AND l.current_quantity > 0
        WHERE p.active = 1
        {"" if not category_id else " AND p.category_id = ?"}
        AND NOT EXISTS (
            SELECT 1
            FROM sale_items si2
            JOIN sales s2 ON si2.sale_id = s2.id
            WHERE si2.product_id = p.id
              AND s2.status = 'active'
              AND (si2.quantity - COALESCE(si2.returned_quantity, 0)) > 0
              {"" if not date_from else " AND DATE(s2.sale_date) >= ?"}
              {"" if not date_to else " AND DATE(s2.sale_date) <= ?"}
        )
        GROUP BY p.id
        ORDER BY stock DESC, p.name ASC
        LIMIT ?
    ''', ([category_id] if category_id else []) + ([date_from] if date_from else []) + ([date_to] if date_to else []) + [max(limit, 20)])]
    for r in slow_movers:
        r['stock'] = round(float(r['stock'] or 0), 2)

    return {
        'filters': {
            'date_from': date_from,
            'date_to': date_to,
            'category_id': category_id,
            'category_name': category_name,
        },
        'summary': {
            'sales': int(summary['sales'] or 0) if summary else 0,
            'units': round(total_units, 2),
            'revenue': round(total_revenue, 2),
            'cost': round(total_cost, 2),
            'profit': round(total_revenue - total_cost, 2),
            'avg_ticket': round(float(summary['avg_ticket'] or 0), 2) if summary else 0,
            'max_ticket': round(float(summary['max_ticket'] or 0), 2) if summary else 0,
            'margin_pct': round(((total_revenue - total_cost) / total_revenue * 100), 2) if total_revenue else 0,
        },
        'best_by_units': top_by_units[0] if top_by_units else None,
        'best_by_revenue': top_by_revenue[0] if top_by_revenue else None,
        'best_by_profit': top_by_profit[0] if top_by_profit else None,
        'top_by_units': top_by_units,
        'top_by_revenue': top_by_revenue,
        'top_by_profit': top_by_profit,
        'by_category': by_category,
        'by_hour': by_hour,
        'by_weekday': by_weekday,
        'slow_movers': slow_movers,
    }


@reports_bp.route('/product-stats', methods=['GET'])
@jwt_required()
def product_stats():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        date_from = request.args.get('date_from')
        date_to = request.args.get('date_to')
        category_id = request.args.get('category_id')
        limit = request.args.get('limit', 10)
        try:
            limit = max(1, min(int(limit), 100))
        except Exception:
            limit = 10
        try:
            category_id = int(category_id) if category_id not in (None, '', 'all', '0') else None
        except Exception:
            category_id = None

        payload = _product_stats_payload(db, date_from, date_to, category_id, limit)

        prev_from, prev_to = _prev_period(date_from, date_to)
        comparison = None
        if prev_from and prev_to:
            prev = _product_stats_payload(db, prev_from, prev_to, category_id, limit)
            cur_s = payload['summary']
            prev_s = prev['summary']
            def _delta(cur, prevv):
                diff = round(cur - prevv, 2)
                pct = round(((cur - prevv) / prevv * 100), 2) if prevv else None
                return {'current': cur, 'previous': prevv, 'diff': diff, 'pct': pct}
            comparison = {
                'previous_period': {'date_from': prev_from, 'date_to': prev_to},
                'deltas': {
                    'sales': _delta(cur_s['sales'], prev_s['sales']),
                    'units': _delta(cur_s['units'], prev_s['units']),
                    'revenue': _delta(cur_s['revenue'], prev_s['revenue']),
                    'profit': _delta(cur_s['profit'], prev_s['profit']),
                    'avg_ticket': _delta(cur_s['avg_ticket'], prev_s['avg_ticket']),
                }
            }
        payload['comparison'] = comparison
        return jsonify(payload), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@reports_bp.route('/inventory-cut', methods=['GET'])
@jwt_required()
def inventory_cut():
    if not is_admin():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        db = Database(get_db_path())
        products = db.fetch_all('''
            SELECT p.id, p.name, p.barcode, p.price, p.cost, p.stock, p.category_id,
                   c.name as category_name, c.color as category_color
            FROM products p
            LEFT JOIN categories c ON p.category_id = c.id
            WHERE p.active = 1
            ORDER BY c.name, p.name
        ''')
        result = []
        for p in products:
            d = dict(p)
            lots = db.fetch_all('''
                SELECT id, batch_number, expiry_date, current_quantity, sale_price,
                       production_date, location
                FROM lots
                WHERE product_id = ? AND current_quantity > 0
                ORDER BY expiry_date ASC
            ''', (d['id'],))
            lots_list = [dict(l) for l in lots]
            lots_total = sum(float(l.get('current_quantity') or 0) for l in lots_list)
            product_stock = float(d.get('stock') or 0)
            d['effective_stock'] = lots_total + product_stock
            d['has_lots'] = lots_total > 0
            d['lots'] = lots_list
            d['lots_count'] = len(lots_list)
            d['value'] = d['effective_stock'] * float(d.get('cost') or 0)
            result.append(d)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500
