from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from config import get_db_path
from utils.database import Database
from utils.permissions import require_permission

settings_bp = Blueprint('settings', __name__)

@settings_bp.route('/', methods=['GET'])
@jwt_required()
@require_permission('settings', 'view')
def get_settings():
    try:
        db = Database(get_db_path())
        
        categories = db.fetch_all('SELECT * FROM categories ORDER BY sort_order, name')
        
        users = db.fetch_all('''
            SELECT id, username, full_name, role, pin, active 
            FROM users 
            ORDER BY id ASC
        ''')
        
        terminals = db.fetch_all('SELECT * FROM terminals')
        
        products = db.fetch_all('''
            SELECT id, name, barcode, price, stock
            FROM products
            WHERE active = 1
            ORDER BY name
        ''')
        
        return jsonify({
            'categories': [dict(c) for c in categories],
            'users': [dict(u) for u in users],
            'terminals': [dict(t) for t in terminals],
            'products': [dict(p) for p in products]
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/permissions', methods=['GET'])
@jwt_required()
@require_permission('settings', 'view')
def get_permissions():
    try:
        db = Database(get_db_path())
        roles = ['cashier', 'admin']
        result = {}
        for r in roles:
            result[r] = db.get_permissions_by_role(r)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/permissions/<role>', methods=['PUT'])
@jwt_required()
@require_permission('users', 'edit')
def update_role_permissions(role):
    try:
        if role not in ['cashier', 'admin']:
            return jsonify({'error': 'Rol no válido'}), 400
        
        if role == 'admin':
            return jsonify({'error': 'Los permisos de administrador no se pueden modificar'}), 400

        data = request.get_json()
        if not isinstance(data, dict):
            return jsonify({'error': 'Formato inválido de permisos'}), 400

        db = Database(get_db_path())
        
        # data esperada: { "sales": {"can_view": 1, "can_create": 1, "can_edit": 0, "can_delete": 0}, ... }
        valid_modules = ['sales', 'products', 'cash_register', 'reports', 'settings', 'users']
        
        with db.write():
            for module, perms in data.items():
                if module not in valid_modules or not isinstance(perms, dict):
                    continue
                can_view = 1 if perms.get('can_view') else 0
                can_create = 1 if perms.get('can_create') else 0
                can_edit = 1 if perms.get('can_edit') else 0
                can_delete = 1 if perms.get('can_delete') else 0

                existing = db.fetch_one('SELECT id FROM permissions WHERE role = ? AND module = ?', (role, module))
                if existing:
                    db.execute('''
                        UPDATE permissions
                        SET can_view = ?, can_create = ?, can_edit = ?, can_delete = ?
                        WHERE id = ?
                    ''', (can_view, can_create, can_edit, can_delete, existing['id']))
                else:
                    db.execute('''
                        INSERT INTO permissions (role, module, can_view, can_create, can_edit, can_delete)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''', (role, module, can_view, can_create, can_edit, can_delete))

        return jsonify({
            'message': f'Permisos actualizados para {role}',
            'permissions': db.get_permissions_by_role(role)
        }), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/terminals', methods=['GET'])
@jwt_required()
@require_permission('sales', 'view')
def get_terminales():
    try:
        db = Database(get_db_path())
        terminals = db.fetch_all('SELECT * FROM terminals WHERE active = 1')
        return jsonify([dict(t) for t in terminals]), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/categories', methods=['POST'])
@jwt_required()
@require_permission('products', 'create')
def create_category():
    try:
        data = request.get_json()
        name = data.get('name')
        color = data.get('color', '#3b82f6')
        sort_order = data.get('sort_order', 0)
        
        if not name:
            return jsonify({'error': 'El nombre de la categoría es requerido'}), 400
        
        db = Database(get_db_path())
        
        existing = db.fetch_one('SELECT id FROM categories WHERE name = ?', (name,))
        if existing:
            return jsonify({'error': 'Ya existe una categoría con este nombre'}), 400
        
        cursor = db.execute('''
            INSERT INTO categories (name, color, sort_order)
            VALUES (?, ?, ?)
        ''', (name, color, sort_order))
        
        return jsonify({
            'message': 'Categoría creada exitosamente',
            'id': cursor.lastrowid
        }), 201
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/categories/<int:cat_id>', methods=['PUT'])
@jwt_required()
@require_permission('products', 'edit')
def update_category(cat_id):
    try:
        data = request.get_json()
        name = data.get('name')
        color = data.get('color')
        sort_order = data.get('sort_order')
        active = data.get('active')
        
        db = Database(get_db_path())
        
        updates = []
        params = []
        
        if name is not None:
            existing = db.fetch_one(
                'SELECT id FROM categories WHERE name = ? AND id != ?',
                (name, cat_id)
            )
            if existing:
                return jsonify({'error': 'Ya existe una categoría con este nombre'}), 400
            updates.append('name = ?')
            params.append(name)
        
        if color is not None:
            updates.append('color = ?')
            params.append(color)
        
        if sort_order is not None:
            updates.append('sort_order = ?')
            params.append(sort_order)
        
        if active is not None:
            updates.append('active = ?')
            params.append(active)
        
        if not updates:
            return jsonify({'error': 'No hay datos para actualizar'}), 400
        
        params.append(cat_id)
        query = f'UPDATE categories SET {", ".join(updates)} WHERE id = ?'
        db.execute(query, params)
        
        return jsonify({'message': 'Categoría actualizada exitosamente'}), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/categories/<int:cat_id>', methods=['DELETE'])
@jwt_required()
@require_permission('products', 'delete')
def delete_category(cat_id):
    try:
        db = Database(get_db_path())
        
        products = db.fetch_one(
            'SELECT COUNT(*) as count FROM products WHERE category_id = ?',
            (cat_id,)
        )
        
        if products['count'] > 0:
            return jsonify({'error': 'No se puede eliminar: hay productos con esta categoría'}), 400
        
        db.execute('DELETE FROM categories WHERE id = ?', (cat_id,))
        
        return jsonify({'message': 'Categoría eliminada exitosamente'}), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/users', methods=['POST'])
@jwt_required()
@require_permission('users', 'create')
def create_user():
    try:
        data = request.get_json()
        username = data.get('username')
        password = data.get('password')
        full_name = data.get('full_name')
        role = data.get('role', 'cashier')
        pin = data.get('pin', '')
        
        if not all([username, password, full_name]):
            return jsonify({'error': 'Todos los campos son requeridos'}), 400
        
        if role not in ['admin', 'cashier']:
            return jsonify({'error': 'Rol no válido. Solo se permite admin o cashier'}), 400
        
        db = Database(get_db_path())
        
        existing = db.fetch_one('SELECT id FROM users WHERE username = ?', (username,))
        if existing:
            return jsonify({'error': 'El nombre de usuario ya existe'}), 400
        
        from utils.security import Security
        security = Security()
        password_hash = security.hash_password(password)
        
        cursor = db.execute('''
            INSERT INTO users (username, password_hash, full_name, role, pin)
            VALUES (?, ?, ?, ?, ?)
        ''', (username, password_hash, full_name, role, pin))
        
        return jsonify({
            'message': 'Usuario creado exitosamente',
            'id': cursor.lastrowid
        }), 201
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/users/<int:user_id>', methods=['PUT'])
@jwt_required()
@require_permission('users', 'edit')
def update_user(user_id):
    try:
        data = request.get_json()
        full_name = data.get('full_name')
        role = data.get('role')
        pin = data.get('pin')
        active = data.get('active')
        password = data.get('password')
        
        if role is not None and role not in ['admin', 'cashier']:
            return jsonify({'error': 'Rol no válido. Solo se permite admin o cashier'}), 400
        
        db = Database(get_db_path())
        
        updates = []
        params = []
        
        if full_name is not None:
            updates.append('full_name = ?')
            params.append(full_name)
        
        if role is not None:
            updates.append('role = ?')
            params.append(role)
        
        if pin is not None:
            updates.append('pin = ?')
            params.append(pin)
        
        if active is not None:
            updates.append('active = ?')
            params.append(active)
        
        if password:
            from utils.security import Security
            security = Security()
            password_hash = security.hash_password(password)
            updates.append('password_hash = ?')
            params.append(password_hash)
        
        if not updates:
            return jsonify({'error': 'No hay datos para actualizar'}), 400
        
        params.append(user_id)
        query = f'UPDATE users SET {", ".join(updates)} WHERE id = ?'
        db.execute(query, params)
        
        return jsonify({'message': 'Usuario actualizado exitosamente'}), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/users/<int:user_id>', methods=['DELETE'])
@jwt_required()
@require_permission('users', 'delete')
def delete_user(user_id):
    try:
        db = Database(get_db_path())
        
        user = db.fetch_one('SELECT id, role FROM users WHERE id = ?', (user_id,))
        if not user:
            return jsonify({'error': 'Usuario no encontrado'}), 404
        
        admin_count = db.fetch_one('SELECT COUNT(*) as count FROM users WHERE role = "admin" AND active = 1')
        if user['role'] == 'admin' and admin_count['count'] <= 1:
            return jsonify({'error': 'No se puede eliminar al único administrador'}), 400
        
        db.execute('UPDATE users SET active = 0 WHERE id = ?', (user_id,))
        
        return jsonify({'message': 'Usuario desactivado exitosamente'}), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/terminals', methods=['POST'])
@jwt_required()
@require_permission('settings', 'create')
def create_terminal():
    try:
        data = request.get_json()
        id = data.get('id')
        name = data.get('name')
        commission_rate = data.get('commission_rate', 0)
        
        if not all([id, name]):
            return jsonify({'error': 'ID y nombre son requeridos'}), 400
        
        db = Database(get_db_path())
        
        db.execute('''
            INSERT OR REPLACE INTO terminals (id, name, commission_rate, active)
            VALUES (?, ?, ?, 1)
        ''', (id, name, commission_rate))
        
        return jsonify({'message': 'Terminal agregada exitosamente'}), 201
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ---------------------------------------------------------------------------
# Sincronización con el host espejo (Fase 7)
# ---------------------------------------------------------------------------
@settings_bp.route('/sync', methods=['GET'])
@jwt_required()
@require_permission('settings', 'view')
def get_sync_settings():
    from utils.sync_push import _get_settings, _read_status
    try:
        data = _get_settings()
        data.update(_read_status())
        return jsonify(data), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/sync', methods=['POST'])
@jwt_required()
@require_permission('settings', 'edit')
def save_sync_settings():
    try:
        data = request.get_json() or {}
        db = Database(get_db_path())

        enabled = data.get('sync_enabled')
        host = data.get('sync_host')
        token = data.get('sync_token')
        interval = data.get('sync_interval')
        mode = data.get('sync_mode')

        if host is not None:
            host = str(host).strip()
            if host:
                if not host.lower().startswith('http'):
                    return jsonify({'error': 'La URL del host debe comenzar con http(s)://'}), 400

        if interval is not None:
            try:
                interval = int(interval)
                interval = max(60, min(3600, interval))
            except (TypeError, ValueError):
                return jsonify({'error': 'El intervalo debe ser un número de segundos'}), 400

        with db.write():
            if enabled is not None:
                val = '1' if str(enabled).strip() in ('1', 'true', 'yes', 'on', 'True') else '0'
                db.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           ('sync_enabled', val))
            if host is not None:
                db.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           ('sync_host', host))
            if token is not None:
                db.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           ('sync_token', str(token).strip()))
            if interval is not None:
                db.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           ('sync_interval', str(interval)))
            if mode is not None:
                m = str(mode).strip().lower()
                if m not in ('push', 'pull_catalog'):
                    m = 'pull_catalog'
                db.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           ('sync_mode', m))

        from utils.sync_push import _get_settings
        return jsonify(_get_settings()), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@settings_bp.route('/sync/now', methods=['POST'])
@jwt_required()
@require_permission('settings', 'edit')
def sync_now():
    try:
        from utils.sync_push import run_sync
        ok, message = run_sync(force=True)
        from utils.sync_push import _get_settings
        return jsonify({'ok': ok, 'message': message, 'settings': _get_settings()}), 200
    except Exception as e:
        return jsonify({'ok': False, 'message': 'Error: %s' % e}), 500
