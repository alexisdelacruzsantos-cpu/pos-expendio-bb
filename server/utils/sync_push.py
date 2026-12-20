#!/usr/bin/env python3
"""
POS Expendio Matamoros - Emisor de sincronización hacia el host (Fase 7).

La tienda sube un snapshot WAL-safe de su base de datos (gzip) al endpoint
/api/sync/db del host configurado. Solo se sube si el contenido cambió (SHA256
por snapshot), para no llenar el host de peticiones vacías cada 5 minutos.

Configuración (tabla `settings`, fuera de git):
  sync_enabled  '1'/'0'
  sync_host     https://<usuario>.pythonanywhere.com
  sync_token    token compartido con el host
  sync_interval segundos (mínimo 60)

El thread daemon se arranca solo en la TIENDA (no en el host).
"""

import gzip
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import get_db_path
from utils.database import Database

SYNC_DEFAULTS = {
    'sync_enabled': '0',
    'sync_host': '',
    'sync_token': '',
    'sync_interval': '300',
    # 'pull_catalog' = tienda JALA catálogo (productos/categorías/promos) desde host (RECOMENDADO).
    # 'push' = legacy: tienda sube BD completa al host (sobrescribe host).
    'sync_mode': 'pull_catalog',
}

_SIG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(get_db_path())), '.last_sync.sig'
)

# Estado de la última sincronización: vive en un archivo FUERA de la BD para no
# alterar el contenido que se sube (un timestamp aquí cambiaría el digest y
# provocaría subidas en bucle).
_STATUS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(get_db_path())), '.last_sync.json'
)

_STATUS_DEFAULTS = {
    'sync_last_ok': '',
    'sync_last_attempt': '',
    'sync_last_error': '',
    'sync_last_msg': '',
}


def _set_setting(db, key, value):
    db.execute(
        'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
        (key, str(value)),
    )


def _read_status():
    try:
        with open(_STATUS_PATH, 'r') as f:
            import json
            data = json.load(f)
        merged = dict(_STATUS_DEFAULTS)
        merged.update({k: v for k, v in data.items() if k in _STATUS_DEFAULTS})
        return merged
    except Exception:
        return dict(_STATUS_DEFAULTS)


def _write_status(ok, msg):
    import json
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    prev = _read_status()
    data = {
        'sync_last_ok': now if ok else prev.get('sync_last_ok', ''),
        'sync_last_attempt': now,
        'sync_last_error': '' if ok else msg,
        'sync_last_msg': msg,
    }
    try:
        with open(_STATUS_PATH, 'w') as f:
            json.dump(data, f)
    except Exception:
        pass


def _get_settings(db=None):
    db = db or Database(get_db_path())
    values = dict(SYNC_DEFAULTS)
    for row in db.fetch_all('SELECT key, value FROM settings'):
        values[row['key']] = row['value']
    return values


def _read_sig():
    try:
        with open(_SIG_PATH, 'r') as f:
            return (f.read() or '').strip()
    except Exception:
        return ''


def _write_sig(sha):
    try:
        with open(_SIG_PATH, 'w') as f:
            f.write(sha)
    except Exception:
        pass


def _snapshot(db_path, dst_path):
    """Foto consistente WAL-safe (sqlite backup API)."""
    if not os.path.exists(db_path):
        return False
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dst_path)
    try:
        with dst:
            src.backup(dst)
        return True
    finally:
        dst.close()
        src.close()


def _digest(db_path):
    """Hash del CONTENIDO lógico de la BD (dump SQL), estable si no cambian los
    datos. El hash de un snapshot SQLite NO es estable entre copias de los
    mismos datos (los bytes del archivo se reordenan), por eso se compara aquí."""
    if not os.path.exists(db_path):
        return ''
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    try:
        h = hashlib.sha256()
        for line in conn.iterdump():
            h.update(line.encode('utf-8', errors='replace'))
        return h.hexdigest()
    finally:
        conn.close()


def _settings_summary(settings, ok, msg):
    _write_status(ok, msg)


def _apply_catalog_payload(db, payload):
    """Aplica catálogo del host a la BD local SIN tocar ventas/caja/usuarios/stats.
    Actualiza: categories, products (sin pisar stock local), promotions y sus relaciones.
    """
    data = (payload or {}).get('data') or {}
    cats = data.get('categories') or []
    prods = data.get('products') or []
    promos = data.get('promotions') or []
    promo_products = data.get('promotion_products') or []
    promo_categories = data.get('promotion_categories') or []

    def cols(table):
        return [r['name'] for r in db.fetch_all(f"PRAGMA table_info({table})")]

    def upsert(table, row, allowed, key='id'):
        keys = [k for k in allowed if k in row and k != key]
        if key not in row or not keys:
            return
        # ensure row exists? use INSERT OR REPLACE but keep unspecified cols by building manually
        existing = db.fetch_one(f"SELECT {key} FROM {table} WHERE {key} = ?", (row[key],))
        if existing:
            sets = ', '.join([f"{k} = ?" for k in keys])
            params = [row.get(k) for k in keys] + [row[key]]
            db.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", params)
        else:
            insert_cols = [key] + keys
            placeholders = ','.join(['?'] * len(insert_cols))
            params = [row.get(c) for c in insert_cols]
            db.execute(f"INSERT INTO {table} ({','.join(insert_cols)}) VALUES ({placeholders})", params)

    with db.write():
        # categories
        cat_ids = []
        for r in cats:
            upsert('categories', r, ['id','name','color','sort_order','active','created_at'])
            if r.get('id') is not None: cat_ids.append(r['id'])
        if cat_ids:
            placeholders = ','.join(['?']*len(cat_ids))
            db.execute(f"UPDATE categories SET active = 0 WHERE id NOT IN ({placeholders})", cat_ids)

        # products: NO tocar stock (lo maneja la tienda por ventas/ajustes)
        prod_ids = []
        for r in prods:
            upsert('products', r, ['id','barcode','name','category_id','price','cost','active','created_at','updated_at'])
            if r.get('id') is not None: prod_ids.append(r['id'])
        if prod_ids:
            placeholders = ','.join(['?']*len(prod_ids))
            db.execute(f"UPDATE products SET active = 0 WHERE id NOT IN ({placeholders})", prod_ids)

        # promotions (solo desactivar faltantes si el host mandó la lista explícita)
        promo_ids = []
        for r in promos:
            upsert('promotions', r, ['id','name','type','buy_quantity','pay_quantity','fixed_price','discount_percent','discount_amount','start_date','end_date','active','created_at'])
            if r.get('id') is not None: promo_ids.append(r['id'])
        if promos is not None:
            if promo_ids:
                placeholders = ','.join(['?']*len(promo_ids))
                db.execute(f"UPDATE promotions SET active = 0 WHERE id NOT IN ({placeholders})", promo_ids)
            elif isinstance(promos, list) and len(promos) == 0:
                # host explícitamente sin promociones
                db.execute("UPDATE promotions SET active = 0")

        # relation tables: replace contents to mirror host exactly
        db.execute('DELETE FROM promotion_products')
        for r in promo_products:
            if r.get('promotion_id') is None or r.get('product_id') is None:
                continue
            if r.get('id') is not None:
                db.execute('INSERT OR IGNORE INTO promotion_products (id, promotion_id, product_id) VALUES (?, ?, ?)',
                           (r.get('id'), r.get('promotion_id'), r.get('product_id')))
            else:
                db.execute('INSERT OR IGNORE INTO promotion_products (promotion_id, product_id) VALUES (?, ?)',
                           (r.get('promotion_id'), r.get('product_id')))
        db.execute('DELETE FROM promotion_categories')
        for r in promo_categories:
            if r.get('promotion_id') is None or r.get('category_id') is None:
                continue
            if r.get('id') is not None:
                db.execute('INSERT OR IGNORE INTO promotion_categories (id, promotion_id, category_id) VALUES (?, ?, ?)',
                           (r.get('id'), r.get('promotion_id'), r.get('category_id')))
            else:
                db.execute('INSERT OR IGNORE INTO promotion_categories (promotion_id, category_id) VALUES (?, ?)',
                           (r.get('promotion_id'), r.get('category_id')))

    return {
        'categories': len(cats), 'products': len(prods), 'promotions': len(promos)
    }


def _pull_catalog(s, db, host, token, force=False):
    # Jala catálogo desde el host y lo aplica localmente (seguro: no toca ventas/usuarios/caja).
    sig_path = _SIG_PATH + '.catalog'
    try:
        # despertar host
        try:
            requests.get(host.rstrip('/') + '/api/sync/ping', timeout=20)
        except requests.exceptions.RequestException:
            pass
        resp = requests.get(host.rstrip('/') + '/api/sync/catalog',
                            headers={'Authorization': 'Bearer ' + token}, timeout=60)
        if resp.status_code != 200:
            msg = 'El host respondió HTTP %s al pedir catálogo: %s' % (resp.status_code, resp.text[:200])
            _settings_summary(s, False, msg)
            return False, msg
        payload = resp.json()
        if not payload.get('ok'):
            msg = 'Respuesta de catálogo inválida'
            _settings_summary(s, False, msg)
            return False, msg
        version = payload.get('catalog_version') or hashlib.sha256(json.dumps(payload.get('data'), sort_keys=True, default=str).encode()).hexdigest()
        last = ''
        try:
            with open(sig_path, 'r') as f: last = (f.read() or '').strip()
        except Exception:
            pass
        if version == last and not force:
            msg = 'Catálogo sin cambios'
            _settings_summary(s, True, msg)
            return True, msg
        counts = _apply_catalog_payload(db, payload)
        try:
            with open(sig_path, 'w') as f: f.write(version)
        except Exception:
            pass
        msg = 'Catálogo actualizado desde host (productos {products}, categorías {categories}, promos {promotions})'.format(**counts)
        _settings_summary(s, True, msg)
        return True, msg
    except requests.exceptions.RequestException as e:
        msg = 'Fallo de conexión con el host: %s' % e
        _settings_summary(s, False, msg)
        return False, msg
    except Exception as e:
        msg = 'Error al jalar catálogo: %s' % e
        _settings_summary(s, False, msg)
        return False, msg


def run_sync(force=False):
    """Ejecuta una sincronización. Devuelve (ok, mensaje).

    force=True ignora el hash guardado y sube igual (botón 'Sincronizar ahora').
    """
    db = Database(get_db_path())
    s = _get_settings(db)
    enabled = str(s.get('sync_enabled', '0')).strip() in ('1', 'true', 'yes', 'on')
    host = (s.get('sync_host') or '').strip()
    token = (s.get('sync_token') or '').strip()
    mode = (s.get('sync_mode') or 'pull_catalog').strip().lower()

    if not enabled:
        return False, 'Sincronización desactivada'
    if not host or not token:
        return False, 'Configura la URL del host y el token'
    if not host.lower().startswith('http'):
        return False, 'El host debe comenzar con http(s)://'

    # Modo seguro por defecto: jalar catálogo desde host (no pisa ventas/usuarios/caja).
    if mode != 'push':
        # safeguard: en equipos configurados como host NO jalar (evitar bucles)
        if str(s.get('pos_role','')).lower() == 'host':
            return False, 'Este equipo está marcado como host (no jala catálogo)'
        return _pull_catalog(s, db, host, token, force=force)

    try:
        with tempfile.TemporaryDirectory(prefix='pos_sync_') as tmp:
            # Cambio detectado por digest lógico (dump), no por bytes del archivo.
            digest = _digest(get_db_path())
            if digest == _read_sig() and not force:
                return True, 'Sin cambios desde la última subida'

            snap = os.path.join(tmp, 'snap.db')
            if not _snapshot(get_db_path(), snap):
                return False, 'No se pudo crear el snapshot de la base de datos'

            with open(snap, 'rb') as f:
                raw = f.read()
            sha = hashlib.sha256(raw).hexdigest()
            payload = gzip.compress(raw)
            headers = {'Authorization': 'Bearer ' + token}
            files = {'file': ('pos.db.gz', payload, 'application/gzip')}
            data = {'sha': sha}
            # Despierta el host si estaba dormido (PythonAnywhere free duerme tras
            # unos minutos sin tráfico) antes de subir el snapshot, para que la
            # primera petición no compita con el arranque del worker.
            try:
                requests.get(host.rstrip('/') + '/api/sync/ping', timeout=20)
            except requests.exceptions.RequestException:
                pass
            resp = requests.post(
                host.rstrip('/') + '/api/sync/db',
                headers=headers,
                files=files,
                data=data,
                timeout=60,
            )
            if resp.status_code == 200:
                _write_sig(digest)
                _settings_summary(s, True, 'Subida exitosa (SHA %s…)' % sha[:8])
                return True, 'Subida exitosa (SHA %s…)' % sha[:8]
            msg = 'El host respondió HTTP %s: %s' % (resp.status_code, resp.text[:200])
            _settings_summary(s, False, msg)
            return False, msg
    except requests.exceptions.RequestException as e:
        msg = 'Fallo de conexión con el host: %s' % e
        _settings_summary(s, False, msg)
        return False, msg
    except Exception as e:
        msg = 'Error en la sincronización: %s' % e
        _settings_summary(s, False, msg)
        return False, msg


def _current_interval():
    try:
        s = _get_settings()
        interval = float(str(s.get('sync_interval', '300') or 300))
        return int(max(60, min(3600, interval)))
    except Exception:
        return 300


def _loop(stop_event):
    while not stop_event.is_set():
        try:
            s = _get_settings()
            enabled = str(s.get('sync_enabled', '0')).strip() in ('1', 'true', 'yes', 'on')
            if enabled and s.get('sync_host', '').strip() and s.get('sync_token', '').strip():
                run_sync()
        except Exception as e:
            try:
                _settings_summary(_get_settings(), False, 'Error en el ciclo: %s' % e)
            except Exception:
                pass
        stop_event.wait(_current_interval())


def start_sync_thread():
    """Arranca el daemon de sincronización (una sola vez). Store-side only."""
    if getattr(start_sync_thread, '_sync_thread', None) is not None:
        return start_sync_thread._sync_thread
    stop = threading.Event()
    thread = threading.Thread(
        target=_loop, args=(stop,), name='sync-push', daemon=True
    )
    thread.start()
    start_sync_thread._sync_thread = thread
    return thread