"""Emails the user the computer's new address when the home's internet address changes.

The phone app finds the computer at the home's public address. Internet providers change that
address from time to time; on the home Wi-Fi the phone finds the new one through the router, but
away from home it can't. So when the address changes, the computer emails it to the user, who
copies it into the phone app. The email holds only the address: the phone
already has the key and the certificate it checks the computer against, so an address from
anywhere else can't impersonate the computer.

The email is sent through the user's own email account (any provider that lets apps send with
an app password: Gmail, Yahoo, iCloud, AOL, Zoho, Fastmail, an internet provider's or their own
domain's mail) and can go to any address, such as a Hotmail one.

The account's password never leaves this computer except to the account's own mail server, over
an encrypted connection whose certificate is checked: it is kept encrypted for the user's Windows
account (siteaccounts), never logged or shown, never sent to the phone, and blanked out of any
error message.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import smtplib
import socket
import ssl
import subprocess
from datetime import datetime
from email.message import EmailMessage
from typing import Optional
from urllib.parse import urlparse

from listingtracker.paths import DATA_DIR

logger = logging.getLogger(__name__)

PATH = DATA_DIR / "address_mail.json"
TIMEOUT = 20
CONNECT_TIMEOUT = 8  # per address, so a dead IPv6 route doesn't use up the whole wait

# Microsoft's personal accounts, which may only allow sending after signing in with Microsoft
MICROSOFT = {"outlook.com", "hotmail.com", "live.com", "msn.com", "passport.com", "outlook.ca",
             "hotmail.ca", "live.ca", "hotmail.co.uk", "live.co.uk", "outlook.co.uk"}

# Mail server (host, port) by the address's domain. Port 465 is encrypted from the start; any
# other port must switch to encryption (STARTTLS) before the password is sent.
SERVERS = {
    "gmail.com": ("smtp.gmail.com", 465),
    "googlemail.com": ("smtp.gmail.com", 465),
    "yahoo.com": ("smtp.mail.yahoo.com", 465),
    "yahoo.ca": ("smtp.mail.yahoo.com", 465),
    "ymail.com": ("smtp.mail.yahoo.com", 465),
    "rocketmail.com": ("smtp.mail.yahoo.com", 465),
    "icloud.com": ("smtp.mail.me.com", 587),
    "me.com": ("smtp.mail.me.com", 587),
    "mac.com": ("smtp.mail.me.com", 587),
    "aol.com": ("smtp.aol.com", 465),
    "zoho.com": ("smtp.zoho.com", 465),
    "zohomail.com": ("smtp.zoho.com", 465),
    "fastmail.com": ("smtp.fastmail.com", 465),
    "gmx.com": ("mail.gmx.com", 587),
    "gmx.net": ("mail.gmx.net", 587),
    "bell.net": ("smtphm.sympatico.ca", 465),
    "sympatico.ca": ("smtphm.sympatico.ca", 465),
    **{d: ("smtp-mail.outlook.com", 587) for d in MICROSOFT},
}

# For an address on the user's own domain: who handles its mail (its MX record), by the end of
# the mail host's name. Only these well-known servers are taken from the lookup; any other domain
# is tried at its own smtp./mail. names, so the password only ever goes to the domain's own
# servers or to one of these.
HOSTED = {
    "google.com": ("smtp.gmail.com", 465),
    "googlemail.com": ("smtp.gmail.com", 465),
    "outlook.com": ("smtp.office365.com", 587),
    "yahoodns.net": ("smtp.mail.yahoo.com", 465),
    "icloud.com": ("smtp.mail.me.com", 587),
    "zoho.com": ("smtp.zoho.com", 465),
    "messagingengine.com": ("smtp.fastmail.com", 465),
}


class MailError(Exception):
    """The email couldn't be sent; the message says why, in the user's words."""


# --- Settings ----------------------------------------------------------------------------------

def _load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, PATH)


def email_address() -> str:
    """The account the emails are sent from; empty when they are turned off."""
    return _load().get("email", "")


def recipient() -> str:
    """Where the emails go: the address the user gave, else their own."""
    s = _load()
    return s.get("to") or s.get("email", "")


def server_setting() -> str:
    """The mail server the user typed in, if any ("host" or "host:port")."""
    s = _load()
    return s.get("server", "") if s.get("server_manual") else ""


def configured() -> bool:
    s = _load()
    return bool(s.get("email") and s.get("password"))


def save(email: str, app_password: Optional[str] = None, to: str = "", server: str = "") -> None:
    """Keep the account. Without a new password the saved one is kept, but only for the same
    account: a changed address needs its own password."""
    from listingtracker.siteaccounts import protect
    state = _load()
    email = email.strip()
    if app_password:
        state["password"] = base64.b64encode(
            protect(app_password.replace(" ", "").encode("utf-8"))).decode()
    elif state.get("email") != email:
        state.pop("password", None)
    state["email"] = email
    state["to"] = to.strip()
    server = server.strip()
    if server:
        _parse_server(server)  # raises on a bad entry
        state["server"], state["server_manual"] = server, True
    else:
        state.pop("server", None)
        state.pop("server_manual", None)
    state.pop("mailed_url", None)
    _save(state)


def turn_off() -> None:
    """Forget the account and its app password."""
    PATH.unlink(missing_ok=True)


def _password(state: dict) -> str:
    from listingtracker.siteaccounts import unprotect
    return unprotect(base64.b64decode(state["password"])).decode("utf-8")


# --- Mail servers ------------------------------------------------------------------------------

def _parse_server(text: str) -> tuple[str, int]:
    text = text.strip().lower()
    host, _, port = text.partition(":")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", host):
        raise MailError("The mail server should look like smtp.example.com or smtp.example.com:587.")
    if port and not (port.isdigit() and 0 < int(port) < 65536):
        raise MailError("The mail server's port should be a number, like 465 or 587.")
    return host, int(port) if port else 465


def _mail_hosts(domain: str) -> list[str]:
    """The domain's mail exchangers (MX), from the computer's own DNS."""
    try:
        out = subprocess.run(["nslookup", "-type=mx", domain], capture_output=True, text=True,
                             timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [h.strip().rstrip(".").lower() for h in re.findall(r"mail exchanger = (\S+)", out)]


def candidate_servers(state: dict) -> list[tuple[str, int]]:
    """Where to send from, in the order to try them."""
    if state.get("server"):
        return [_parse_server(state["server"])]
    domain = state["email"].rsplit("@", 1)[-1].lower()
    if domain in SERVERS:
        return [SERVERS[domain]]
    for mx in _mail_hosts(domain):
        for suffix, server in HOSTED.items():
            if mx == suffix or mx.endswith("." + suffix):
                return [server]
    # Not guessed: a mistyped domain's server could belong to anyone, so the password only goes
    # to a server the user names
    raise MailError(f"This app doesn't know {domain}'s mail server. Type it in \"Mail server\": "
                    "your email provider's help pages list it as the SMTP or outgoing server "
                    "(for example smtp.example.com:465).")


# --- The email ---------------------------------------------------------------------------------

def is_server_url(url: str) -> bool:
    u = urlparse(url or "")
    return u.scheme == "https" and bool(u.hostname) and not u.username and u.path in ("", "/")


def shown_address(url: str) -> str:
    """The address as the email shows it: "host:port", without "https://", so mail apps don't
    turn it into a web link (the computer's certificate is its own, so a browser would only show
    a warning). The phone app adds the https back."""
    return url.split("://", 1)[-1].rstrip("/")


def compose(sender: str, url: str, test: bool = False, to: str = "", owner: str = "") -> EmailMessage:
    """The new-address email: to the user, or with `owner` to someone the owner shared the
    listings with (invitemail)."""
    # No link into the app: Gmail removes links that aren't web addresses. The phone app fills in
    # the address copied from this email instead.
    address = shown_address(url)
    when = datetime.now().strftime("%B %-d at %-I:%M %p") if os.name != "nt" \
        else datetime.now().strftime("%B %#d at %#I:%M %p")
    if owner:
        opening = (f"The internet address of {owner}'s computer changed ({when}), so the Durham "
                   f"Listings app can't find {owner}'s listings until you give it the new one.")
    elif test:
        opening = ("This is how the email will look when your home's internet address changes. "
                   "Your computer's address right now is below.")
    else:
        opening = (f"Your home's internet address changed ({when}), so the Durham Listings app "
                   "can't find your computer while your phone is away from home.")
    steps = [
        "Press and hold the address below, then tap Copy.",
        "Open the Durham Listings app and tap Enter new address. The copied address fills in "
        "by itself.",
        "Leave the API key empty and tap Connect.",
    ]
    picture = ("Or download the QR code picture attached to this email, open the app, tap "
               "Use the QR code picture from the email, and pick it.")
    text = (
        f"{opening}\n\nTo reconnect the phone app:\n"
        + "".join(f"{i}. {step}\n" for i, step in enumerate(steps, 1))
        + f"\n{address}\n\n{picture}\n\nOn your home Wi-Fi, the app finds the new address by "
        "itself.\n"
    )
    html = (
        f"<p>{opening}</p><p>To reconnect the phone app:</p><ol>"
        + "".join(f"<li>{step}</li>" for step in steps)
        + "</ol>"
        f'<p style="font-family:Consolas,monospace;font-size:20px;font-weight:bold;'
        f'padding:10px 14px;background:#eef1ff;border-radius:6px;display:inline-block">{address}</p>'
        f"<p>{picture}</p>"
        "<p>On your home Wi-Fi, the app finds the new address by itself.</p>"
    )
    msg = EmailMessage()
    msg["Subject"] = ("Durham Listings: test email" if test
                      else f"Durham Listings: {owner}'s computer has a new address" if owner
                      else "Durham Listings: your computer has a new address")
    msg["From"] = sender
    msg["To"] = to or sender
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    msg.add_attachment(address_qr_png(address), maintype="image", subtype="png",
                       filename="durham-listings-address.png")
    return msg


def address_qr_png(address: str) -> bytes:
    """A QR code holding only the address ("host:port"). The phone app reads it to reconnect its
    existing pairing; it carries no key, so the email is no more sensitive than the address."""
    return qr_png(address)


def qr_png(data: str) -> bytes:
    """A QR code picture, large enough for the phone app to read from a saved copy."""
    import qrcode
    from io import BytesIO
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=16, border=4)
    qr.add_data(data)
    qr.make(fit=True)
    buf = BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    return buf.getvalue()


def _scrub(text: str, password: str, user: str = "") -> str:
    """Blank the password out of a message, in every form it travels to the server."""
    if not password:
        return text
    forms = {password, base64.b64encode(password.encode()).decode()}
    for prefix in ("\0", f"\0{user}\0", f"{user}\0"):  # AUTH PLAIN: "\0user\0password"
        forms.add(base64.b64encode(f"{prefix}{password}".encode()).decode())
    for f in sorted(forms, key=len, reverse=True):
        text = text.replace(f, "•••")
    # AUTH PLAIN carries "\0user\0password" in one piece
    return re.sub(r"(AUTH\s+(PLAIN|LOGIN|XOAUTH2)\s+)\S+", r"\1•••", text, flags=re.I)


def _open_socket(host: str, port: int, timeout: float) -> socket.socket:
    """Connect over IPv4 first: on many home networks IPv6 has no route out, and each IPv6
    attempt would otherwise hang for the whole timeout before IPv4 is tried."""
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda i: i[0] != socket.AF_INET)
    last: Optional[OSError] = None
    for family, kind, proto, _, addr in infos:
        sock = socket.socket(family, kind, proto)
        sock.settimeout(min(timeout, CONNECT_TIMEOUT))
        try:
            sock.connect(addr)
        except OSError as e:
            last = e
            sock.close()
            continue
        sock.settimeout(timeout)
        return sock
    raise last or OSError(f"{host} has no address")


def _connect(host: str, port: int) -> smtplib.SMTP:
    context = ssl.create_default_context()  # checks the server's certificate and name
    if port == 465:
        class SSLServer(smtplib.SMTP_SSL):
            def _get_socket(self, host, port, timeout):
                return self.context.wrap_socket(_open_socket(host, port, timeout),
                                                server_hostname=self._host)
        server = SSLServer(host, port, timeout=TIMEOUT, context=context)
    else:
        class Server(smtplib.SMTP):
            def _get_socket(self, host, port, timeout):
                return _open_socket(host, port, timeout)
        server = Server(host, port, timeout=TIMEOUT)
        try:
            server.starttls(context=context)  # raises when the server can't encrypt
        except Exception:
            server.close()
            raise
    if not isinstance(server.sock, ssl.SSLSocket):  # never send the password unencrypted
        server.close()
        raise MailError(f"{host} didn't offer an encrypted connection, so the password wasn't sent.")
    return server


def _login(server: smtplib.SMTP, user: str, password: str) -> None:
    """Sign in with one method only. smtplib's login() tries the next method after a refusal,
    and Gmail hangs up on the second try, which hid its "password not accepted" answer behind
    "Connection unexpectedly closed"."""
    server.ehlo_or_helo_if_needed()
    methods = server.esmtp_features.get("auth", "").upper().split()
    method = next((m for m in ("PLAIN", "LOGIN") if m in methods), None)
    if not method:
        raise MailError("The mail server doesn't take a password sign-in.")
    server.user, server.password = user, password
    server.auth(method, getattr(server, "auth_" + method.lower()))  # raises on a refusal


def _auth_problem(state: dict, host: str) -> str:
    domain = state["email"].rsplit("@", 1)[-1].lower()
    if domain in MICROSOFT or host == "smtp-mail.outlook.com":
        return ("Microsoft didn't accept the password. Outlook and Hotmail accounts may only let "
                "apps send email after signing in with Microsoft, which this app can't do yet. "
                "Instead, send from another account (such as Gmail) and put your Hotmail address "
                "in \"Send to\".")
    if host == "smtp.gmail.com":
        return ("Gmail didn't accept the app password. Make a new one at "
                "myaccount.google.com/apppasswords (2-Step Verification must be on), paste all "
                "16 letters here, and check the email address is the same Google account.")
    return ("The email account didn't accept the password. Check the address, and that the "
            "password is an app password made in the account's security settings, not the "
            "account's own password.")


def _send(state: dict, msg: EmailMessage) -> None:
    """Send through the account's mail server, trying the likely servers in turn; raises
    MailError, whose message never contains the password."""
    password = _password(state)
    problem = "the mail server couldn't be found"
    servers = candidate_servers(state)
    for host, port in servers:
        try:
            server = _connect(host, port)
        except MailError as e:
            problem = str(e)
            continue
        except Exception as e:  # the password hasn't been sent yet
            problem = f"{host}:{port}: {e}"
            continue  # not this server: try the next
        try:
            with server:
                _login(server, state["email"], password)
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            # The server is right but turned the password down: stop here rather than hand the
            # password to the next guess
            raise MailError(_auth_problem(state, host)) from None
        except Exception as e:
            raise MailError(_scrub(f"The email couldn't be sent: {e}", password, state["email"])) from None
        if not state.get("server"):
            state["server"] = f"{host}:{port}"  # found it; use it from now on
        return
    raise MailError(_scrub(
        f"Couldn't reach your email account's mail server ({problem}). Type the server in "
        "\"Mail server\": your email provider's help pages list it as the SMTP or outgoing "
        "server.", password))


def load_state() -> dict:
    return _load()


def save_state(state: dict) -> None:
    _save(state)


def send(msg: EmailMessage) -> None:
    """Send an email from the user's account (msg's "To" set, "From" filled in here); raises
    MailError."""
    state = _load()
    if not (state.get("email") and state.get("password")):
        raise MailError("Set up your email first: Pair Mobile → Recovery email.")
    del msg["From"]
    msg["From"] = state["email"]
    found = state.get("server")
    _send(state, msg)
    if state.get("server") != found:  # found the mail server: keep it, and nothing else
        fresh = _load()
        fresh["server"] = state["server"]
        _save(fresh)


def send_test(url: str) -> None:
    """Send the email now, with the current address; raises MailError."""
    state = _load()
    if not (state.get("email") and state.get("password")):
        raise MailError("Enter your email address and app password first.")
    _send(state, compose(state["email"], url, test=True, to=state.get("to", "")))
    if is_server_url(url):
        state["mailed_url"] = url
    _save(state)


def on_address(url: str) -> None:
    """Called whenever the computer checks how it can be reached from outside: emails the address
    when it differs from the last one emailed, to the user and to the people who joined by an
    emailed invite (invitemail). A failed email is tried again on the next check."""
    state = _load()
    if not (state.get("email") and state.get("password")) or not is_server_url(url):
        return
    try:
        from listingtracker import invitemail
        invitemail.on_address(url)
    except Exception as e:
        logger.warning("Couldn't email the new address to shared phones (%s)", type(e).__name__)
    state = _load()
    if state.get("mailed_url") == url:
        return
    try:
        _send(state, compose(state["email"], url, to=state.get("to", "")))
    except MailError as e:
        logger.warning("Couldn't email the computer's new address: %s", e)
        return
    except Exception as e:  # never let anything unexpected carry the password into the log
        logger.warning("Couldn't email the computer's new address (%s)", type(e).__name__)
        return
    state["mailed_url"] = url
    _save(state)
    logger.info("Emailed the computer's new address")
