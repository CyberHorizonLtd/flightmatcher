import os
import smtplib
import threading
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from queue import Empty, Queue
from urllib.parse import urlencode

from dotenv import load_dotenv

load_dotenv()


def get_app_base_url() -> str:
    return os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")


def build_privacy_url() -> str:
    return f"{get_app_base_url()}/privacy"


def build_delete_request_url(email: str | None = None) -> str:
    base_url = f"{get_app_base_url()}/request-delete"
    if not email:
        return base_url
    return f"{base_url}?{urlencode({'email': email})}"


def build_delete_url(delete_token: str) -> str:
    return f"{get_app_base_url()}/delete/{delete_token}"


def build_travel_group_url(travel_group_token: str) -> str:
    return f"{get_app_base_url()}/travel-groups/{travel_group_token}"


@dataclass(slots=True)
class EmailJob:
    to_email: str
    subject: str
    html_content: str


class MailClient:
    def __init__(self):
        self.mail_server = os.getenv("MAIL_SERVER")
        self.mail_port = int(os.getenv("MAIL_PORT", "587"))
        self.mail_username = os.getenv("MAIL_USERNAME")
        self.mail_password = os.getenv("MAIL_PASSWORD")
        self._queue: Queue[EmailJob] = Queue()
        self._worker = threading.Thread(target=self._worker_loop, name="mail-queue-worker", daemon=True)
        self._worker.start()

    def _has_configuration(self) -> bool:
        return all([self.mail_server, self.mail_username, self.mail_password])

    def _deliver_email(self, job: EmailJob) -> bool:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = job.subject
            msg["From"] = self.mail_username
            msg["To"] = job.to_email
            msg.attach(MIMEText(job.html_content, "html"))

            print(f"Sending queued email to {job.to_email}...", flush=True)
            if self.mail_port == 465:
                with smtplib.SMTP_SSL(self.mail_server, self.mail_port) as server:
                    server.login(self.mail_username, self.mail_password)
                    server.sendmail(self.mail_username, job.to_email, msg.as_string())
            else:
                with smtplib.SMTP(self.mail_server, self.mail_port) as server:
                    server.starttls()
                    server.login(self.mail_username, self.mail_password)
                    server.sendmail(self.mail_username, job.to_email, msg.as_string())

            print(f"✓ Email delivered to {job.to_email}", flush=True)
            return True

        except smtplib.SMTPAuthenticationError as exc:
            print(f"ERROR: Authentication failed for {self.mail_username}: {exc}", flush=True)
            return False
        except smtplib.SMTPException as exc:
            print(f"ERROR: SMTP error while sending to {job.to_email}: {exc}", flush=True)
            return False
        except Exception as exc:
            print(f"ERROR: Failed to send email to {job.to_email}: {exc}", flush=True)
            return False

    def _worker_loop(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=0.5)
            except Empty:
                continue

            try:
                if not self._has_configuration():
                    print("ERROR: Mail configuration incomplete in .env file", flush=True)
                else:
                    self._deliver_email(job)
            finally:
                self._queue.task_done()

    def send_email(self, to_email: str, subject: str, html_content: str) -> bool:
        """Queue an email for background delivery"""
        if not self._has_configuration():
            print("ERROR: Mail configuration incomplete in .env file", flush=True)
            return False

        job = EmailJob(to_email=to_email, subject=subject, html_content=html_content)
        self._queue.put(job)
        print(f"📬 Email queued for {to_email} (queue size: {self._queue.qsize()})", flush=True)
        return True


mail_client = MailClient()


def build_button(label: str, url: str, background: str, text_color: str = "#ffffff") -> str:
    return (
        f'<a href="{escape(url, quote=True)}" '
        f'style="display:inline-block;padding:12px 20px;border-radius:999px;'
        f'background:{background};color:{text_color};text-decoration:none;'
        f'font-weight:700;margin:0 8px 8px 0;">{escape(label)}</a>'
    )


def build_email_shell(
    title: str,
    intro: str,
    body_html: str,
    recipient_email: str,
    primary_button_html: str = "",
    secondary_button_html: str = "",
    include_privacy_buttons: bool = True,
    footer_note: str = "",
) -> str:
    privacy_extract = (
        "We use your name, email address, Facebook link, flight numbers, and flight dates only to match you "
        "with travel buddies. Your data stays stored until the next August 31 at the latest, "
        "unless you ask us to delete it sooner."
    )

    footer_buttons = ""
    if include_privacy_buttons:
        footer_buttons = (
            build_button("Privacy Policy", build_privacy_url(), "#ecf1ff", "#3949ab")
            + build_button("Delete My Data", build_delete_request_url(recipient_email), "#ffe3e3", "#c92a2a")
        )

    return f"""
    <html>
        <body style="margin:0;background:#eef2ff;padding:28px 12px;font-family:Arial,sans-serif;color:#1f2937;">
            <div style="max-width:620px;margin:0 auto;background:#ffffff;border-radius:28px;overflow:hidden;box-shadow:0 18px 40px rgba(76, 81, 191, 0.18);">
                <div style="padding:32px 32px 24px;background:linear-gradient(135deg,#2947a9 0%,#6f3cc3 100%);color:#ffffff;">
                    <div style="font-size:13px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.82;">Flight Buddy Matcher</div>
                    <h1 style="margin:12px 0 10px;font-size:30px;line-height:1.15;">{escape(title)}</h1>
                    <p style="margin:0;font-size:16px;line-height:1.6;color:rgba(255,255,255,0.92);">{escape(intro)}</p>
                </div>

                <div style="padding:32px;">
                    <div style="font-size:16px;line-height:1.7;color:#334155;">{body_html}</div>

                    {(f'<div style="margin-top:28px;">{primary_button_html}{secondary_button_html}</div>' if primary_button_html or secondary_button_html else '')}

                    <div style="margin-top:32px;padding:22px;border-radius:22px;background:#f7f8ff;border:1px solid #dbe4ff;">
                        <div style="font-size:14px;font-weight:700;color:#2947a9;margin-bottom:10px;">Privacy extract</div>
                        <p style="margin:0 0 12px;font-size:14px;line-height:1.7;color:#475569;">{escape(privacy_extract)}</p>
                        <p style="margin:0 0 14px;font-size:14px;line-height:1.7;color:#475569;">
                            Matched travelers can see the contact details you submitted through your personal travel-group page so you can coordinate with them.
                        </p>
                        {footer_buttons}
                    </div>

                    {(f'<p style="margin:24px 0 0;font-size:13px;line-height:1.6;color:#64748b;">{escape(footer_note)}</p>' if footer_note else '')}
                </div>
            </div>
        </body>
    </html>
    """


def send_notification_to_new_user(
    email: str,
    travel_group_token: str,
    flight_hu: str,
    flight_usa: str,
) -> bool:
    """Send match notification to the newly registered user"""
    group_link = build_travel_group_url(travel_group_token)
    html_content = build_email_shell(
        title="Travel Buddy Found",
        intro="A new traveler matches one of your travel groups.",
        recipient_email=email,
        body_html=(
            "<p>Good news. Another traveler now matches your itinerary.</p>"
            f"<p>Your personal dashboard contains two flight cards: <strong>{escape(flight_hu)}</strong> for leaving Hungary and <strong>{escape(flight_usa)}</strong> for arriving in the USA.</p>"
        ),
        primary_button_html=build_button("Open My Travel Groups", group_link, "#2947a9"),
    )
    return mail_client.send_email(email, "Travel Buddy Found", html_content)


def send_notification_to_match(
    match_email: str,
    travel_group_token: str,
    flight_hu: str,
    flight_usa: str,
) -> bool:
    """Send match notification to an existing user about a new traveler"""
    group_link = build_travel_group_url(travel_group_token)
    html_content = build_email_shell(
        title="New Travel Buddy",
        intro="Another traveler joined one of your flight groups.",
        recipient_email=match_email,
        body_html=(
            "<p>A new traveler joined your matching route.</p>"
            f"<p>Open your personal dashboard to review the <strong>{escape(flight_hu)}</strong> leaving-flight card and the <strong>{escape(flight_usa)}</strong> arriving-flight card.</p>"
        ),
        primary_button_html=build_button("Open My Travel Groups", group_link, "#2947a9"),
    )
    return mail_client.send_email(match_email, "New Travel Buddy", html_content)


def send_privacy_email(email: str, travel_group_token: str) -> bool:
    """Send privacy summary after a successful registration"""
    group_link = build_travel_group_url(travel_group_token)
    html_content = build_email_shell(
        title="Your Privacy Summary",
        intro="Here is the short version of how your travel data is used.",
        recipient_email=email,
        body_html=(
            "<p>We collect your name, email address, Facebook profile link, flight numbers, and flight dates only to match you "
            "with people on the same trip so you can find travel buddies.</p>"
            "<p>Your data is never sold, and it stays in the system until the next August 31 at the latest unless "
            "you request deletion sooner.</p>"
        ),
        primary_button_html=build_button("Open My Travel Groups", group_link, "#2947a9"),
        secondary_button_html=build_button("Read Privacy Policy", build_privacy_url(), "#ecf1ff", "#3949ab"),
    )
    return mail_client.send_email(email, "Your Flight Buddy Matcher Privacy Summary", html_content)


def send_delete_confirmation_email(email: str, delete_token: str) -> bool:
    """Send a live delete link that stays valid for 15 minutes"""
    delete_url = build_delete_url(delete_token)
    html_content = build_email_shell(
        title="Delete Your Data",
        intro="Use the button below if you want to permanently remove your data.",
        recipient_email=email,
        body_html=(
            "<p>We received a request to delete your Flight Buddy Matcher data.</p>"
            "<p>This secure delete link stays live for 15 minutes. When you open it, you can permanently remove "
            "your name, email address, Facebook profile link, flight numbers, and matching preferences.</p>"
        ),
        primary_button_html=build_button("Delete My Data", delete_url, "#c92a2a"),
        include_privacy_buttons=False,
        footer_note="If you did not request deletion, you can ignore this email.",
    )
    return mail_client.send_email(email, "Delete Your Flight Buddy Matcher Data", html_content)
