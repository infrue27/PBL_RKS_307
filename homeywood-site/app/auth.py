import re
import time
from threading import Lock

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required, login_user, logout_user

from .extensions import db
from .models import User
from .uploads import upload_url

from sqlalchemy.exc import IntegrityError

auth_bp = Blueprint("auth", __name__, url_prefix="/api")

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._]{3,30}$")

# Logging login: login berhasil customer tidak dicatat (hemat log).
# Customer baru dicatat kalau gagal login >= FAIL_LOG_THRESHOLD kali dalam FAIL_WINDOW_SECONDS.
FAIL_LOG_THRESHOLD = 5
FAIL_WINDOW_SECONDS = 15 * 60
_failed_logins = {}  # email -> [jumlah_gagal, waktu_gagal_pertama]
_failed_lock = Lock()


def _count_failed_login(email):
    """Tambah hitungan gagal login untuk email ini, kembalikan jumlah terbarunya."""
    now = time.time()
    with _failed_lock:
        if len(_failed_logins) > 1000:  # bersihkan entri kedaluwarsa agar memori tidak membengkak
            for k in [k for k, v in _failed_logins.items() if now - v[1] > FAIL_WINDOW_SECONDS]:
                del _failed_logins[k]
            if len(_failed_logins) > 5000:
                _failed_logins.clear()
        entry = _failed_logins.get(email)
        if not entry or now - entry[1] > FAIL_WINDOW_SECONDS:
            entry = [0, now]
            _failed_logins[email] = entry
        entry[0] += 1
        return entry[0]


def _reset_failed_login(email):
    with _failed_lock:
        _failed_logins.pop(email, None)

def user_to_dict(user):
    return {
        "id": user.id,
        "full_name": user.full_name,
        "name": user.full_name,
        "username": user.username,
        "display_name": user.username,
        "email": user.email,
        "phone": user.phone,
        "address": user.address,
        "role": user.role,
        "avatar_path": user.avatar_path,
        "avatar_url": upload_url(user.avatar_path),
    }


@auth_bp.route("/me")
def me():
    if current_user.is_authenticated:
        return jsonify({"user": user_to_dict(current_user)})
    return jsonify({"user": None})


@auth_bp.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}

    full_name = (data.get("full_name") or "").strip()
    username = (data.get("username") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    address = (data.get("address") or "").strip()
    password = data.get("password") or ""

    if not all([full_name, username, email, phone, address, password]):
        return jsonify({"error": "Lengkapi semua data terlebih dahulu."}), 400
    if not USERNAME_RE.match(username): #Validasi53-59
        return jsonify({"error": "Username 3-30 karakter, hanya huruf/angka/titik/underscore."}), 400
    if any(w in username.lower() for w in ("admin", "homeywood", "penjual")):
        return jsonify({"error": "Username ini tidak tersedia, coba yang lain."}), 400
    if len(password) < 8:
        return jsonify({"error": "Kata sandi minimal 8 karakter."}), 400
    if len(password) > 128:
        return jsonify({"error": "Kata sandi maksimal 128 karakter."}), 400

    if User.query.filter(db.func.lower(User.email) == email).first():
        return jsonify({"error": "Email sudah terdaftar."}), 409
    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        return jsonify({"error": "Username sudah dipakai, coba yang lain."}), 409

    user = User(
        full_name=full_name,
        username=username,
        email=email,
        phone=phone,
        address=address,
        role="customer",
    )
    user.set_password(password)
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Email atau username sudah terdaftar."}), 409

    current_app.logger.info("User baru terdaftar: %s", user.email)
    login_user(user)
    return jsonify({"user": user_to_dict(user)}), 201


@auth_bp.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Payload JSON tidak valid."}), 400

    raw_email = data.get("email")
    raw_password = data.get("password")

    # Defense A10: Tolak jika tipe data bukan string (cegah TypeError/AttributeError 500)
    if not isinstance(raw_email, str) or not isinstance(raw_password, str):
        return jsonify({"error": "Format input tidak valid. Email dan password harus berupa teks."}), 400

    # Defense A09: Hapus karakter newline (\r\n) sebelum masuk ke log
    email = re.sub(r'[\r\n\t]', '', raw_email).strip().lower()
    password = raw_password

    if not email or not password:
        return jsonify({"error": "Isi email dan password."}), 400
    if len(password) > 128:
        return jsonify({"error": "Email atau password salah."}), 401

    user = User.query.filter(db.func.lower(User.email) == email).first()
    if not user or not user.check_password(password):
        if user and user.is_admin:
            # Akun admin: setiap kegagalan dicatat
            current_app.logger.warning("Login admin GAGAL untuk %r dari %s", email, request.remote_addr)
        else:
            # Customer (atau email tidak dikenal): dicatat setelah gagal 5 kali
            n = _count_failed_login(email)
            if n >= FAIL_LOG_THRESHOLD:
                current_app.logger.warning(
                    "Login gagal %d kali untuk %r dari %s", n, email, request.remote_addr
                )
        return jsonify({"error": "Email atau password salah."}), 401

    _reset_failed_login(email)
    if not user.is_active:
        return jsonify({"error": "Akun ini dinonaktifkan. Hubungi admin."}), 403

    login_user(user)
    if user.is_admin:
        current_app.logger.info("Admin login berhasil: %s dari %s", user.email, request.remote_addr)
    return jsonify({"user": user_to_dict(user)})


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return jsonify({"ok": True})