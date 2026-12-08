import os
import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SPLITEASY_SECRET_KEY", "spliteasy-secret-key-change-in-prod")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "spliteasy.db")

if not os.path.exists(DB_PATH):
    from init_db import init_db
    init_db()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


# ---------- HTML PAGE ROUTES ----------

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("splitter"))
    session.pop("is_guest", None)
    return render_template("login.html")


@app.route("/guest")
def guest_mode():
    session.clear()
    session["is_guest"] = True
    return redirect(url_for("splitter"))


@app.route("/splitter")
def splitter():
    if "user_id" not in session and not session.get("is_guest"):
        return redirect(url_for("index"))

    conn = get_db()
    states = conn.execute(
        "SELECT state_code, state_name, state_tax_rate FROM StateTaxes ORDER BY state_name"
    ).fetchall()

    user_info = None
    if "user_id" in session:
        user_info = conn.execute(
            """
            SELECT u.user_id, u.user_username, u.user_email, u.state_code,
                   s.state_name, s.state_tax_rate
            FROM Users u
            JOIN StateTaxes s ON u.state_code = s.state_code
            WHERE u.user_id = ?
            """,
            (session["user_id"],),
        ).fetchone()

    conn.close()
    return render_template(
        "splitter.html",
        states=states,
        user=user_info,
        is_guest=session.get("is_guest", False),
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


# ---------- RESTFUL API ENDPOINTS ----------

@app.route("/api/states", methods=["GET"])
def api_states():
    conn = get_db()
    rows = conn.execute(
        "SELECT state_code, state_name, state_tax_rate FROM StateTaxes ORDER BY state_name"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json() or {}
    username = data.get("username", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "").strip()
    state_code = data.get("state_code", "").strip().upper()

    if not all([username, email, password, state_code]):
        return jsonify({"error": "All fields are required."}), 400

    hashed_password = generate_password_hash(password)

    conn = get_db()
    try:
        cur = conn.execute(
            "INSERT INTO Users (user_username, user_email, user_password, state_code) VALUES (?, ?, ?, ?)",
            (username, email, hashed_password, state_code),
        )
        conn.commit()
        session.clear()
        session["user_id"] = cur.lastrowid
        return jsonify({"message": "Account created", "redirect": url_for("splitter")}), 201
    except sqlite3.IntegrityError:
        return jsonify({"error": "Username or email already exists."}), 409
    finally:
        conn.close()


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json() or {}
    identifier = (data.get("identifier") or data.get("email") or "").strip().lower()
    password = data.get("password", "").strip()

    if not identifier or not password:
        return jsonify({"error": "Username/email and password are required."}), 400

    conn = get_db()
    user = conn.execute(
        """
        SELECT user_id, user_password
        FROM Users
        WHERE LOWER(user_email) = ? OR LOWER(user_username) = ?
        """,
        (identifier, identifier),
    ).fetchone()
    conn.close()

    if not user or not check_password_hash(user["user_password"], password):
        return jsonify({"error": "Invalid username/email or password."}), 401

    session.clear()
    session["user_id"] = user["user_id"]
    return jsonify({"message": "Logged in", "redirect": url_for("splitter")}), 200


@app.route("/api/account", methods=["PUT"])
def api_update_account():
    if "user_id" not in session:
        return jsonify({"error": "Unauthorized."}), 401

    data = request.get_json() or {}
    username = data.get("username", "").strip()
    email = data.get("email", "").strip().lower()
    state_code = data.get("state_code", "").strip().upper()
    change_password = bool(data.get("change_password"))
    new_password = data.get("new_password", "").strip()
    confirm_password = data.get("confirm_password", "").strip()

    if not username or not email or not state_code:
        return jsonify({"error": "Username, email, and home state are required."}), 400

    conn = get_db()
    user = conn.execute(
        "SELECT user_id, user_password FROM Users WHERE user_id = ?",
        (session["user_id"],),
    ).fetchone()

    if not user:
        conn.close()
        return jsonify({"error": "User not found."}), 404

    password_to_save = user["user_password"]
    if change_password:
        if not new_password or not confirm_password:
            conn.close()
            return jsonify({"error": "Please enter and confirm your new password."}), 400
        if new_password != confirm_password:
            conn.close()
            return jsonify({"error": "New password and confirmation do not match."}), 400
        if check_password_hash(user["user_password"], new_password):
            conn.close()
            return jsonify({"error": "New password cannot match your current password."}), 400
        password_to_save = generate_password_hash(new_password)

    conflict = conn.execute(
        """
        SELECT user_id FROM Users
        WHERE (LOWER(user_username) = LOWER(?) OR LOWER(user_email) = ?) AND user_id != ?
        """,
        (username, email, session["user_id"]),
    ).fetchone()

    if conflict:
        conn.close()
        return jsonify({"error": "That username or email is already in use."}), 409

    conn.execute(
        """
        UPDATE Users
        SET user_username = ?, user_email = ?, user_password = ?, state_code = ?
        WHERE user_id = ?
        """,
        (username, email, password_to_save, state_code, session["user_id"]),
    )
    conn.commit()
    conn.close()

    return jsonify({
        "message": "Account settings updated!",
        "user": {
            "username": username,
            "email": email,
            "state_code": state_code
        }
    }), 200


@app.route("/api/bills", methods=["GET"])
def api_get_bills():
    if "user_id" not in session:
        return jsonify({"error": "Login required to view saved bills."}), 401

    date_filter = request.args.get("date", "").strip()
    time_filter = request.args.get("time", "").strip()

    query = "SELECT * FROM Bills WHERE user_id = ?"
    params = [session["user_id"]]

    if date_filter:
        query += " AND DATE(bill_entry_timestamp) = ?"
        params.append(date_filter)
    if time_filter:
        query += " AND strftime('%H:%M', bill_entry_timestamp) = ?"
        params.append(time_filter)

    query += " ORDER BY bill_entry_timestamp DESC"

    conn = get_db()
    bills_rows = conn.execute(query, params).fetchall()

    results = []
    for b in bills_rows:
        bill_dict = {
            "bill_id": b["bill_id"],
            "user_id": b["user_id"],
            "bill_title": b["bill_title"],
            "split_mode": b["bill_split_mode"],
            "subtotal": b["bill_subtotal"],
            "tip_percent": b["bill_tip_percent"],
            "tax_amount": b["bill_tax_amount"],
            "tip_amount": b["bill_tip_amount"],
            "total_amount": b["bill_total_amount"],
            "entry_timestamp": b["bill_entry_timestamp"],
        }

        participants = conn.execute(
            "SELECT * FROM Participants WHERE bill_id = ?", (b["bill_id"],)
        ).fetchall()

        part_list = []
        for p in participants:
            p_dict = {
                "participant_id": p["participant_id"],
                "bill_id": p["bill_id"],
                "participant_name": p["participant_name"],
                "owed_amount": p["participant_owed_amount"],
            }
            items = conn.execute(
                "SELECT item_name, item_price FROM Items WHERE participant_id = ?",
                (p["participant_id"],),
            ).fetchall()
            p_dict["items"] = [dict(i) for i in items]
            part_list.append(p_dict)

        bill_dict["participants"] = part_list
        results.append(bill_dict)

    conn.close()
    return jsonify(results)


@app.route("/api/bills", methods=["POST"])
def api_create_bill():
    if "user_id" not in session:
        return jsonify({"error": "Guest users cannot save bills. Please log in or sign up."}), 401

    data = request.get_json() or {}
    bill_title = data.get("bill_title", "").strip() or "Untitled Bill"
    split_mode = data.get("split_mode", "equal")
    tip_percent = float(data.get("tip_percent") or 0)
    state_code = data.get("state_code", "").strip().upper()
    participants = data.get("participants", [])

    if not participants:
        return jsonify({"error": "Add at least one participant."}), 400

    conn = get_db()
    state_row = conn.execute(
        "SELECT state_tax_rate FROM StateTaxes WHERE state_code = ?", (state_code,)
    ).fetchone()
    tax_rate = float(state_row["state_tax_rate"]) if state_row else 0.0

    num_people = len(participants)

    if split_mode == "equal":
        subtotal = round(float(data.get("subtotal") or 0), 2)
        tax_amount = round(subtotal * tax_rate, 2)
        tip_amount = round(subtotal * (tip_percent / 100.0), 2)
        total_amount = round(subtotal + tax_amount + tip_amount, 2)
        even_share = round(total_amount / num_people, 2)
        for p in participants:
            p["owed_amount"] = even_share
            p["items"] = []

        diff = round(total_amount - sum(p["owed_amount"] for p in participants), 2)
        if diff != 0:
            participants[0]["owed_amount"] = round(participants[0]["owed_amount"] + diff, 2)
    else:
        subtotal = 0.0
        for p in participants:
            items = p.get("items", [])
            person_sub = sum(float(i.get("item_price") or 0) for i in items)
            p["person_sub"] = person_sub
            subtotal += person_sub

        subtotal = round(subtotal, 2)
        tax_amount = round(subtotal * tax_rate, 2)
        tip_amount = round(subtotal * (tip_percent / 100.0), 2)
        total_amount = round(subtotal + tax_amount + tip_amount, 2)

        for p in participants:
            ratio = (p["person_sub"] / subtotal) if subtotal > 0 else 0.0
            tax_share = round(tax_amount * ratio, 2)
            tip_share = round(tip_amount * ratio, 2)
            p["owed_amount"] = round(p["person_sub"] + tax_share + tip_share, 2)

        diff = round(total_amount - sum(p["owed_amount"] for p in participants), 2)
        if diff != 0:
            highest_spender = max(participants, key=lambda x: x["person_sub"])
            highest_spender["owed_amount"] = round(highest_spender["owed_amount"] + diff, 2)

    entry_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cur = conn.execute(
        """
        INSERT INTO Bills (
            user_id, bill_title, bill_split_mode, bill_subtotal,
            bill_tip_percent, bill_tax_amount, bill_tip_amount, bill_total_amount, bill_entry_timestamp
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session["user_id"],
            bill_title,
            split_mode,
            subtotal,
            tip_percent,
            tax_amount,
            tip_amount,
            total_amount,
            entry_timestamp,
        ),
    )
    bill_id = cur.lastrowid

    for p in participants:
        p_cur = conn.execute(
            "INSERT INTO Participants (bill_id, participant_name, participant_owed_amount) VALUES (?, ?, ?)",
            (bill_id, p.get("participant_name", "Person").strip() or "Person", p["owed_amount"]),
        )
        participant_id = p_cur.lastrowid

        if split_mode == "itemized":
            for item in p.get("items", []):
                name = item.get("item_name", "").strip()
                price = float(item.get("item_price") or 0)
                if name:
                    conn.execute(
                        "INSERT INTO Items (participant_id, item_name, item_price) VALUES (?, ?, ?)",
                        (participant_id, name, round(price, 2)),
                    )

    conn.commit()
    conn.close()
    return jsonify({"message": "Bill saved!", "bill_id": bill_id}), 201


if __name__ == "__main__":
    app.run(debug=True)
