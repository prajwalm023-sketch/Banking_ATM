import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-demo-secret-key")
DATABASE = os.path.join(os.path.dirname(__file__), "bank.db")

# SQLite connections are created separately for each request/thread.
def get_db():
    conn = sqlite3.connect(DATABASE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = get_db()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                account_number TEXT NOT NULL UNIQUE,
                balance REAL NOT NULL DEFAULT 1000 CHECK(balance >= 0)
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                transaction_type TEXT NOT NULL,
                amount REAL NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
        """)
        # Create 10 sample customers only if they do not already exist.
        for i in range(1, 11):
            username = f"customer{i}"
            exists = conn.execute(
                "SELECT id FROM users WHERE username = ?", (username,)
            ).fetchone()
            if not exists:
                conn.execute("""
                    INSERT INTO users
                    (username, full_name, password_hash, account_number, balance)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    username,
                    f"Customer {i}",
                    generate_password_hash("Demo@123"),
                    f"100000000{i}",
                    10000.0
                ))
        conn.commit()
    finally:
        conn.close()

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

def get_current_user():
    conn = get_db()
    try:
        return conn.execute(
            "SELECT id, username, full_name, account_number, balance "
            "FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
    finally:
        conn.close()

def valid_amount(raw):
    try:
        amount = round(float(raw), 2)
        if amount <= 0 or amount > 10000000:
            return None
        return amount
    except (TypeError, ValueError):
        return None

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        full_name = request.form.get("full_name", "").strip()
        password = request.form.get("password", "")
        if not username or not full_name or len(password) < 8:
            flash("Enter all details. Password must be at least 8 characters.", "error")
            return render_template("register.html")
        conn = get_db()
        try:
            # BEGIN IMMEDIATE serializes database writers safely.
            conn.execute("BEGIN IMMEDIATE")
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            account_number = f"2{count + 100000000:09d}"
            conn.execute("""
                INSERT INTO users
                (username, full_name, password_hash, account_number, balance)
                VALUES (?, ?, ?, ?, 1000)
            """, (username, full_name, generate_password_hash(password), account_number))
            conn.commit()
            flash(f"Registration successful. Your account number is {account_number}. Initial balance: Rs. 1,000.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("That username is already taken. Choose another.", "error")
        finally:
            conn.close()
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db()
        try:
            user = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
        finally:
            conn.close()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            flash("Welcome back!", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    conn = get_db()
    try:
        user = conn.execute(
            "SELECT id, username, full_name, account_number, balance "
            "FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        history = conn.execute("""
            SELECT transaction_type, amount, details, created_at
            FROM transactions WHERE user_id = ?
            ORDER BY id DESC LIMIT 10
        """, (session["user_id"],)).fetchall()
    finally:
        conn.close()
    return render_template("dashboard.html", user=user, history=history)

@app.route("/deposit", methods=["POST"])
@login_required
def deposit():
    amount = valid_amount(request.form.get("amount"))
    if amount is None:
        flash("Enter a valid positive amount.", "error")
        return redirect(url_for("dashboard"))
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE users SET balance = balance + ? WHERE id = ?",
                     (amount, session["user_id"]))
        conn.execute("""
            INSERT INTO transactions (user_id, transaction_type, amount, details)
            VALUES (?, 'Deposit', ?, 'Cash deposit')
        """, (session["user_id"], amount))
        conn.commit()
        flash(f"Deposit of Rs. {amount:,.2f} successful.", "success")
    except Exception:
        conn.rollback()
        flash("Deposit failed. Please try again.", "error")
    finally:
        conn.close()
    return redirect(url_for("dashboard"))

@app.route("/withdraw", methods=["POST"])
@login_required
def withdraw():
    amount = valid_amount(request.form.get("amount"))
    if amount is None:
        flash("Enter a valid positive amount.", "error")
        return redirect(url_for("dashboard"))
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("""
            UPDATE users SET balance = balance - ?
            WHERE id = ? AND balance >= ?
        """, (amount, session["user_id"], amount))
        if cur.rowcount != 1:
            conn.rollback()
            flash("Insufficient balance.", "error")
            return redirect(url_for("dashboard"))
        conn.execute("""
            INSERT INTO transactions (user_id, transaction_type, amount, details)
            VALUES (?, 'Withdrawal', ?, 'ATM cash withdrawal')
        """, (session["user_id"], amount))
        conn.commit()
        flash(f"Withdrawal of Rs. {amount:,.2f} successful.", "success")
    except Exception:
        conn.rollback()
        flash("Withdrawal failed. Please try again.", "error")
    finally:
        conn.close()
    return redirect(url_for("dashboard"))

@app.route("/transfer", methods=["POST"])
@login_required
def transfer():
    receiver_account = request.form.get("receiver_account", "").strip()
    amount = valid_amount(request.form.get("amount"))
    if amount is None:
        flash("Enter a valid positive amount.", "error")
        return redirect(url_for("dashboard"))
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sender_id = session["user_id"]
        receiver = conn.execute(
            "SELECT id FROM users WHERE account_number = ?", (receiver_account,)
        ).fetchone()
        if not receiver:
            conn.rollback()
            flash("Receiver account was not found.", "error")
            return redirect(url_for("dashboard"))
        if receiver["id"] == sender_id:
            conn.rollback()
            flash("You cannot transfer money to your own account.", "error")
            return redirect(url_for("dashboard"))
        cur = conn.execute("""
            UPDATE users SET balance = balance - ?
            WHERE id = ? AND balance >= ?
        """, (amount, sender_id, amount))
        if cur.rowcount != 1:
            conn.rollback()
            flash("Insufficient balance.", "error")
            return redirect(url_for("dashboard"))
        conn.execute("UPDATE users SET balance = balance + ? WHERE id = ?",
                     (amount, receiver["id"]))
        conn.execute("""
            INSERT INTO transactions (user_id, transaction_type, amount, details)
            VALUES (?, 'Transfer sent', ?, ?)
        """, (sender_id, amount, f"Sent to account {receiver_account}"))
        conn.execute("""
            INSERT INTO transactions (user_id, transaction_type, amount, details)
            VALUES (?, 'Transfer received', ?, ?)
        """, (receiver["id"], amount, f"Received from account ID {sender_id}"))
        conn.commit()
        flash(f"Transfer of Rs. {amount:,.2f} completed.", "success")
    except Exception:
        conn.rollback()
        flash("Transfer failed. Please try again.", "error")
    finally:
        conn.close()
    return redirect(url_for("dashboard"))

@app.route("/concurrency-demo", methods=["POST"])
@login_required
def concurrency_demo():
    # Ten worker threads each deposit Rs. 10 into the logged-in account.
    user_id = session["user_id"]
    worker_count = 10
    amount_each = 10.0
    results = []
    result_lock = threading.Lock()

    def worker():
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE users SET balance = balance + ? WHERE id = ?",
                         (amount_each, user_id))
            conn.execute("""
                INSERT INTO transactions (user_id, transaction_type, amount, details)
                VALUES (?, 'Thread deposit', ?, 'Concurrency demonstration')
            """, (user_id, amount_each))
            conn.commit()
            message = "One thread deposited Rs. 10 successfully."
        except Exception as exc:
            conn.rollback()
            message = f"Thread failed: {exc}"
        finally:
            conn.close()
        with result_lock:
            results.append(message)

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [executor.submit(worker) for _ in range(worker_count)]
        for future in futures:
            future.result()

    flash(f"Concurrency test finished: {len(results)} worker threads attempted deposits. Expected total deposit: Rs. {worker_count * amount_each:.2f}.", "success")
    return redirect(url_for("dashboard"))

@app.errorhandler(404)
def not_found(error):
    return "Page not found.", 404

if __name__ == "__main__":
    init_db()
    # threaded=True allows Flask's development server to handle requests
    # using multiple request threads. Do not use Flask's dev server in production.
    app.run(host="127.0.0.1", port=5000, debug=True, threaded=True)
