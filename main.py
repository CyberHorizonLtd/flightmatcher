import os
import re
import sys
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import func, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import database
import models
from mailer import (
    send_delete_confirmation_email,
    send_notification_to_match,
    send_notification_to_new_user,
    send_privacy_email,
)
from token_utils import generate_chained_uuid_token, generate_delete_token, get_token_expiry, is_token_valid

sys.stdout.flush()
sys.stderr.flush()

app = FastAPI()

template_dir = Path(__file__).parent / "templates"
jinja_env = Environment(
    loader=FileSystemLoader(str(template_dir)),
    autoescape=select_autoescape(["html", "xml"]),
    cache_size=0,
)

HUNGARIAN_MULTI_CHAR_LETTERS = ("dzs", "cs", "dz", "gy", "ly", "ny", "sz", "ty", "zs")
MAX_NAME_LENGTH = 120
MAX_FLIGHT_NUMBER_LENGTH = 12


def render_template(name: str, context: dict) -> str:
    template = jinja_env.get_template(name)
    return template.render(**context)


def render_index_page(
    request: Request,
    message: str | None = None,
    error: bool = False,
    field_errors: dict[str, str] | None = None,
    form_values: dict[str, object] | None = None,
) -> HTMLResponse:
    html = render_template(
        "index.html",
        {
            "request": request,
            "message": message,
            "error": error,
            "field_errors": field_errors or {},
            "old_values": form_values or {},
        },
    )
    return HTMLResponse(content=html)


def get_contact_email() -> str:
    return os.getenv("MAIL_USERNAME", "flightmatch@localhost")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def normalize_name(name: str) -> str:
    return " ".join(name.strip().split())


def sanitize_name(name: str) -> str:
    normalized = normalize_name(name)
    if not normalized:
        raise ValueError("Please enter your full name.")
    if len(normalized) > MAX_NAME_LENGTH:
        raise ValueError("Name is too long.")
    if not all(character.isalpha() or character in {" ", "-", "'", ".", "’"} for character in normalized):
        raise ValueError("Name can contain only letters, spaces, hyphens, apostrophes, and periods.")
    return normalized


def normalize_facebook_link(fb_link: str) -> str:
    return fb_link.strip()


def is_valid_facebook_link(fb_link: str) -> bool:
    normalized = normalize_facebook_link(fb_link).lower()
    allowed_prefixes = (
        "https://facebook.com/",
        "https://www.facebook.com/",
        "https://fb.com/",
        "https://www.fb.com/",
    )
    return any(normalized.startswith(prefix) for prefix in allowed_prefixes)


def normalize_flight_number(flight_number: str) -> str:
    compact = re.sub(r"\s+", "", flight_number.strip().upper())
    match = re.fullmatch(r"([A-Z]+)(\d+)([A-Z]*)", compact)
    if not match:
        return compact

    carrier_code, numeric_part, suffix = match.groups()
    normalized_numeric = str(int(numeric_part)) if numeric_part else ""
    return f"{carrier_code}{normalized_numeric}{suffix}"


def sanitize_flight_number(flight_number: str) -> str:
    normalized = normalize_flight_number(flight_number)
    if not normalized:
        raise ValueError("Please enter a flight number.")
    if len(normalized) > MAX_FLIGHT_NUMBER_LENGTH:
        raise ValueError("Flight number is too long.")
    if not re.fullmatch(r"[A-Z0-9]+", normalized):
        raise ValueError("Flight number can contain only letters, numbers, and spaces.")
    if not any(character.isalpha() for character in normalized) or not any(character.isdigit() for character in normalized):
        raise ValueError("Flight number must include both letters and numbers.")
    return normalized


def normalize_flight_date(flight_date: str) -> str:
    normalized = flight_date.strip()
    return datetime.strptime(normalized, "%Y-%m-%d").date().isoformat()


def format_flight_date(flight_date: str | None) -> str:
    if not flight_date:
        return "Date not set"
    try:
        return datetime.strptime(flight_date, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return flight_date


def get_hungarian_family_initial(name: str) -> str:
    normalized = normalize_name(name)
    if not normalized:
        return ""

    family_name = normalized.split()[0]
    lowered = family_name.lower()

    for letter_group in HUNGARIAN_MULTI_CHAR_LETTERS:
        if lowered.startswith(letter_group):
            return family_name[: len(letter_group)]

    return family_name[:1]


def format_public_name(name: str | None, email: str) -> str:
    normalized = normalize_name(name or "")
    if not normalized:
        return email.split("@", 1)[0]

    parts = normalized.split()
    family_initial = get_hungarian_family_initial(parts[0])
    given_names = " ".join(parts[1:])

    if given_names:
        return f"{family_initial}. {given_names}"
    return f"{family_initial}."


def render_privacy_page(
    request: Request,
    request_email: str = "",
    message: str | None = None,
    error: bool = False,
) -> HTMLResponse:
    html = render_template(
        "privacy_policy.html",
        {
            "request": request,
            "request_email": request_email,
            "message": message,
            "error": error,
            "contact_email": get_contact_email(),
        },
    )
    return HTMLResponse(content=html)


def generate_unique_travel_group_token(db: Session, reserved_tokens: set[str] | None = None) -> str:
    reserved_tokens = reserved_tokens or set()
    while True:
        token = generate_chained_uuid_token()
        if token in reserved_tokens:
            continue
        existing = db.query(models.User).filter(models.User.travel_group_token == token).first()
        if not existing:
            return token


def ensure_user_schema() -> None:
    inspector = inspect(database.engine)
    if "users" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    statements: list[str] = []

    if "name" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN name VARCHAR")
    if "flight_hu_date" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN flight_hu_date VARCHAR")
    if "flight_usa_date" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN flight_usa_date VARCHAR")
    if "privacy_consent" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN privacy_consent BOOLEAN DEFAULT 0")
    if "created_at" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN created_at DATETIME")
    if "delete_token" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN delete_token VARCHAR")
    if "delete_token_expires_at" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN delete_token_expires_at DATETIME")
    if "travel_group_token" not in existing_columns:
        statements.append("ALTER TABLE users ADD COLUMN travel_group_token VARCHAR")

    with database.engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
        connection.execute(text("UPDATE users SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"))
        connection.execute(text("UPDATE users SET privacy_consent = 0 WHERE privacy_consent IS NULL"))
        connection.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_travel_group_token ON users (travel_group_token)")
        )

    session = database.SessionLocal()
    try:
        reserved_tokens = set()
        users = session.query(models.User).all()
        for user in users:
            if user.name:
                try:
                    user.name = sanitize_name(user.name)
                except ValueError:
                    user.name = normalize_name(user.name)
            if user.flight_hu:
                try:
                    user.flight_hu = sanitize_flight_number(user.flight_hu)
                except ValueError:
                    user.flight_hu = normalize_flight_number(user.flight_hu)
            if user.flight_hu_date:
                try:
                    user.flight_hu_date = normalize_flight_date(user.flight_hu_date)
                except ValueError:
                    pass
            if user.flight_usa:
                try:
                    user.flight_usa = sanitize_flight_number(user.flight_usa)
                except ValueError:
                    user.flight_usa = normalize_flight_number(user.flight_usa)
            if user.flight_usa_date:
                try:
                    user.flight_usa_date = normalize_flight_date(user.flight_usa_date)
                except ValueError:
                    pass

        users_without_token = (
            session.query(models.User)
            .filter(
                (models.User.travel_group_token.is_(None))
                | (models.User.travel_group_token == "")
            )
            .all()
        )
        for user in users_without_token:
            token = generate_unique_travel_group_token(session, reserved_tokens)
            reserved_tokens.add(token)
            user.travel_group_token = token
        session.commit()
    finally:
        session.close()


def get_retention_deadline(created_at: datetime) -> datetime:
    deadline = datetime(created_at.year, 8, 31, 23, 59, 59)
    if created_at > deadline:
        deadline = datetime(created_at.year + 1, 8, 31, 23, 59, 59)
    return deadline


def purge_expired_user_data(db: Session) -> int:
    now = datetime.utcnow()
    users = db.query(models.User).all()
    expired_users = [
        user
        for user in users
        if user.created_at and get_retention_deadline(user.created_at) <= now
    ]

    if not expired_users:
        return 0

    for user in expired_users:
        db.delete(user)
    db.commit()

    print(f"🧹 Purged {len(expired_users)} expired user record(s)", flush=True)
    return len(expired_users)


def get_user_by_delete_token(db: Session, token: str) -> models.User | None:
    return db.query(models.User).filter(models.User.delete_token == token).first()


def get_user_by_travel_group_token(db: Session, token: str) -> models.User | None:
    return db.query(models.User).filter(models.User.travel_group_token == token).first()


def clear_delete_token(user: models.User, db: Session) -> None:
    user.delete_token = None
    user.delete_token_expires_at = None
    db.commit()


def render_delete_confirmation(
    request: Request,
    token_valid: bool,
    seconds_remaining: int = 0,
    error_message: str | None = None,
) -> HTMLResponse:
    html = render_template(
        "delete_confirmation.html",
        {
            "request": request,
            "token_valid": token_valid,
            "seconds_remaining": seconds_remaining,
            "error_message": error_message,
        },
    )
    status_code = 200 if token_valid else 400
    return HTMLResponse(content=html, status_code=status_code)


def delete_user_records(db: Session, email: str) -> int:
    normalized_email = normalize_email(email)
    users = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).all()
    deleted_count = len(users)
    for user in users:
        db.delete(user)
    db.commit()
    return deleted_count


def serialize_group_members(users: list[models.User], current_user_id: int) -> list[dict]:
    ordered_users = sorted(
        users,
        key=lambda user: (
            user.id != current_user_id,
            normalize_name(user.name or "").lower(),
            user.email.lower(),
        ),
    )

    serialized = []
    for user in ordered_users:
        serialized.append(
            {
                "id": user.id,
                "name": user.name or "",
                "public_name": format_public_name(user.name, user.email),
                "email": user.email,
                "fb_link": user.fb_link,
                "is_me": user.id == current_user_id,
            }
        )
    return serialized


models.Base.metadata.create_all(bind=database.engine)
ensure_user_schema()


def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/")
async def home(request: Request):
    return render_index_page(request)


@app.get("/privacy")
async def privacy_policy(request: Request, email: str = ""):
    return render_privacy_page(request, request_email=email)


@app.get("/request-delete")
async def request_delete_page(request: Request, email: str = ""):
    return render_privacy_page(request, request_email=email)


@app.post("/request-delete")
async def request_delete_link(
    request: Request,
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    normalized_email = normalize_email(email)
    purge_expired_user_data(db)

    user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
    if user:
        user.delete_token = generate_delete_token()
        user.delete_token_expires_at = get_token_expiry()
        db.commit()
        send_delete_confirmation_email(user.email, user.delete_token)
        print(f"📧 Delete link queued for {user.email}", flush=True)
    else:
        print(f"📧 Delete link requested for unknown email: {normalized_email}", flush=True)

    return render_privacy_page(
        request,
        request_email=normalized_email,
        message="If we found an account for that email address, we sent a delete link that stays valid for 15 minutes.",
    )


@app.get("/delete/{token}")
async def confirm_delete(request: Request, token: str, db: Session = Depends(get_db)):
    purge_expired_user_data(db)
    user = get_user_by_delete_token(db, token)

    if not user:
        return render_delete_confirmation(
            request,
            token_valid=False,
            error_message="This delete link is invalid or has already been used.",
        )

    if not is_token_valid(user.delete_token_expires_at):
        clear_delete_token(user, db)
        return render_delete_confirmation(
            request,
            token_valid=False,
            error_message="This delete link has expired. Request a new one from the privacy page.",
        )

    seconds_remaining = max(
        0,
        int((user.delete_token_expires_at - datetime.utcnow()).total_seconds()),
    )
    return render_delete_confirmation(request, token_valid=True, seconds_remaining=seconds_remaining)


@app.post("/delete/{token}")
async def delete_data(request: Request, token: str, db: Session = Depends(get_db)):
    purge_expired_user_data(db)
    user = get_user_by_delete_token(db, token)

    if not user:
        return render_delete_confirmation(
            request,
            token_valid=False,
            error_message="This delete link is invalid or has already been used.",
        )

    if not is_token_valid(user.delete_token_expires_at):
        clear_delete_token(user, db)
        return render_delete_confirmation(
            request,
            token_valid=False,
            error_message="This delete link has expired. Request a new one from the privacy page.",
        )

    deleted_count = delete_user_records(db, user.email)
    print(f"🗑️ Deleted {deleted_count} record(s) for {user.email}", flush=True)

    html = render_template("delete_success.html", {"request": request})
    return HTMLResponse(content=html)


@app.get("/travel-groups/{travel_group_token}")
async def view_travel_groups(request: Request, travel_group_token: str, db: Session = Depends(get_db)):
    purge_expired_user_data(db)
    user = get_user_by_travel_group_token(db, travel_group_token)

    if not user:
        return HTMLResponse(content="Travel group link not found.", status_code=404)

    leaving_users = (
        db.query(models.User)
        .filter(models.User.flight_hu == user.flight_hu)
        .filter(models.User.flight_hu_date == user.flight_hu_date)
        .all()
    )
    arriving_users = (
        db.query(models.User)
        .filter(models.User.flight_usa == user.flight_usa)
        .filter(models.User.flight_usa_date == user.flight_usa_date)
        .all()
    )

    html = render_template(
        "travel_groups.html",
        {
            "request": request,
            "current_user": {
                "id": user.id,
                "name": user.name or "",
                "public_name": format_public_name(user.name, user.email),
                "flight_hu": user.flight_hu,
                "flight_hu_date": format_flight_date(user.flight_hu_date),
                "flight_usa": user.flight_usa,
                "flight_usa_date": format_flight_date(user.flight_usa_date),
            },
            "leaving_group": {
                "title": "Leaving Hungary",
                "flight_number": user.flight_hu,
                "flight_date": format_flight_date(user.flight_hu_date),
                "members": serialize_group_members(leaving_users, user.id),
            },
            "arriving_group": {
                "title": "Arriving in the USA",
                "flight_number": user.flight_usa,
                "flight_date": format_flight_date(user.flight_usa_date),
                "members": serialize_group_members(arriving_users, user.id),
            },
        },
    )
    return HTMLResponse(content=html)


@app.get("/group/{flight_type}/{flight_number}")
async def legacy_public_group_link(flight_type: str, flight_number: str):
    del flight_type, flight_number
    return HTMLResponse(
        content=(
            "<html><body style='font-family:Arial,sans-serif;padding:40px;background:#f8fafc;'>"
            "<div style='max-width:620px;margin:0 auto;background:#ffffff;padding:32px;border-radius:20px;"
            "box-shadow:0 18px 40px rgba(15,23,42,0.12);'>"
            "<h1 style='margin:0 0 12px;color:#111827;'>Personal travel group link required</h1>"
            "<p style='color:#475569;line-height:1.7;'>Travel groups are now available only through the personal link sent in your emails so the page can highlight you and show your two flight cards.</p>"
            "<p style='color:#475569;line-height:1.7;'><a href='/' style='color:#3b5bcc;font-weight:700;text-decoration:none;'>Back to home</a> "
            "<a href='/privacy' style='margin-left:14px;color:#3b5bcc;font-weight:700;text-decoration:none;'>Privacy policy</a></p>"
            "</div></body></html>"
        ),
        status_code=410,
    )


@app.post("/register")
async def register(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    fb_link: str = Form(...),
    flight_hu: str = Form(...),
    flight_hu_date: str = Form(...),
    flight_usa: str = Form(...),
    flight_usa_date: str = Form(...),
    only_full_match: bool = Form(False),
    privacy_consent: bool = Form(False),
    db: Session = Depends(get_db),
):
    form_values = {
        "name": name,
        "email": email,
        "fb_link": fb_link,
        "flight_hu": flight_hu,
        "flight_hu_date": flight_hu_date,
        "flight_usa": flight_usa,
        "flight_usa_date": flight_usa_date,
        "only_full_match": only_full_match,
        "privacy_consent": privacy_consent,
    }

    flight_field_errors: dict[str, str] = {}
    if not flight_hu.strip():
        flight_field_errors["flight_hu"] = "Please enter your leaving Hungary flight number."
    if not flight_usa.strip():
        flight_field_errors["flight_usa"] = "Please enter your entering USA flight number."
    if flight_field_errors:
        return render_index_page(
            request,
            message="Please fill in the highlighted flight number field.",
            error=True,
            field_errors=flight_field_errors,
            form_values=form_values,
        )

    try:
        normalized_name = sanitize_name(name)
    except ValueError as error:
        return render_index_page(request, str(error), True, form_values=form_values)

    normalized_email = normalize_email(email)
    normalized_fb_link = normalize_facebook_link(fb_link)
    print(f"\n🔵 [REGISTER] User registering: {normalized_email}", flush=True)
    print(
        f"   Name: {normalized_name}, Flight HU: {flight_hu} on {flight_hu_date}, Flight USA: {flight_usa} on {flight_usa_date}, Full match: {only_full_match}, Privacy: {privacy_consent}",
        flush=True,
    )

    if not privacy_consent:
        msg = "You must agree to the privacy policy to register."
        return render_index_page(request, msg, True, form_values=form_values)

    if not is_valid_facebook_link(normalized_fb_link):
        msg = "Please enter a Facebook profile link that starts with https://facebook.com/ or https://fb.com/."
        return render_index_page(
            request,
            msg,
            True,
            field_errors={"fb_link": msg},
            form_values=form_values,
        )

    purge_expired_user_data(db)
    try:
        f_hu = sanitize_flight_number(flight_hu)
        f_usa = sanitize_flight_number(flight_usa)
        f_hu_date = normalize_flight_date(flight_hu_date)
        f_usa_date = normalize_flight_date(flight_usa_date)
    except ValueError as error:
        msg = str(error)
        field_errors = {}
        if "flight number" in msg.lower():
            field_errors = {
                "flight_hu": msg,
                "flight_usa": msg,
            }
        return render_index_page(
            request,
            msg,
            True,
            field_errors=field_errors,
            form_values=form_values,
        )

    existing_user = (
        db.query(models.User)
        .filter(func.lower(models.User.email) == normalized_email)
        .first()
    )
    if existing_user:
        print(f"❌ Duplicate email blocked before insert: {normalized_email}", flush=True)
        msg = "This email is already registered. Please use a different email address."
        return render_index_page(
            request,
            msg,
            True,
            field_errors={"email": msg},
            form_values=form_values,
        )

    try:
        user = models.User(
            name=normalized_name,
            email=normalized_email,
            fb_link=normalized_fb_link,
            flight_hu=f_hu,
            flight_hu_date=f_hu_date,
            flight_usa=f_usa,
            flight_usa_date=f_usa_date,
            travel_group_token=generate_unique_travel_group_token(db),
            only_full_match=only_full_match,
            privacy_consent=True,
        )
        db.add(user)
        db.commit()
        print("✓ User saved to database", flush=True)
    except IntegrityError:
        db.rollback()
        print(f"❌ Duplicate email detected: {normalized_email}", flush=True)
        msg = "This email is already registered. Please use a different email address."
        return render_index_page(
            request,
            msg,
            True,
            field_errors={"email": msg},
            form_values=form_values,
        )

    print("📧 Queueing privacy summary email...", flush=True)
    send_privacy_email(normalized_email, user.travel_group_token)

    all_others = db.query(models.User).filter(models.User.email != normalized_email).all()
    print(f"📍 Found {len(all_others)} other users in database", flush=True)
    matches = []

    for other in all_others:
        outbound_match = other.flight_hu == f_hu and other.flight_hu_date == f_hu_date
        return_match = other.flight_usa == f_usa and other.flight_usa_date == f_usa_date
        print(
            f"   - {other.email}: outbound={outbound_match} ({other.flight_hu} {other.flight_hu_date} vs {f_hu} {f_hu_date}), "
            f"return={return_match} ({other.flight_usa} {other.flight_usa_date} vs {f_usa} {f_usa_date})",
            flush=True,
        )

        if only_full_match or other.only_full_match:
            if outbound_match and return_match:
                matches.append(other)
                print("     ✓ MATCH (full match required)", flush=True)
        elif return_match:
            matches.append(other)
            print("     ✓ MATCH (return flight enough)", flush=True)

    if matches:
        print(f"\n📧 Queueing {len(matches)} match notification(s)...", flush=True)
        send_notification_to_new_user(normalized_email, user.travel_group_token, f_hu, f_usa)
        for match in matches:
            if match.travel_group_token:
                send_notification_to_match(match.email, match.travel_group_token, match.flight_hu, match.flight_usa)
    else:
        print("📧 No matches found - no match notification queued", flush=True)

    html = render_template(
        "register_success.html",
        {
            "request": request,
            "match_count": len(matches),
            "travel_group_url": f"/travel-groups/{user.travel_group_token}",
            "current_user": {
                "name": user.name,
                "flight_hu": user.flight_hu,
                "flight_hu_date": format_flight_date(user.flight_hu_date),
                "flight_usa": user.flight_usa,
                "flight_usa_date": format_flight_date(user.flight_usa_date),
            },
        },
    )
    return HTMLResponse(content=html)
