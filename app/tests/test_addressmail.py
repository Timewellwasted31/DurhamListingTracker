import json

import pytest

from listingtracker import addressmail

URL = "https://203.0.113.9:8443"


@pytest.fixture(autouse=True)
def no_shares(tmp_path, monkeypatch):
    """The new-address email also goes to people the listings are shared with: none here."""
    from listingtracker import accesskeys
    monkeypatch.setattr(accesskeys, "PATH", tmp_path / "access_keys.json")


@pytest.fixture
def mail(tmp_path, monkeypatch):
    monkeypatch.setattr(addressmail, "PATH", tmp_path / "address_mail.json")
    sent = []
    monkeypatch.setattr(addressmail, "_send", lambda state, msg: sent.append(msg))
    return sent


def test_off_until_set_up(mail):
    addressmail.on_address(URL)
    assert not addressmail.configured() and mail == []


def test_the_app_password_is_never_stored_readable(mail):
    addressmail.save("me@example.com", "abcd efgh ijkl mnop")
    raw = addressmail.PATH.read_text(encoding="utf-8")
    assert "abcdefghijklmnop" not in raw and "abcd" not in raw
    assert addressmail._password(json.loads(raw)) == "abcdefghijklmnop"


def test_emails_each_new_address_once(mail):
    addressmail.save("me@example.com", "pw")
    addressmail.on_address(URL)
    addressmail.on_address(URL)
    assert len(mail) == 1
    addressmail.on_address("https://203.0.113.10:8443")
    assert len(mail) == 2
    assert mail[1]["To"] == mail[1]["From"] == "me@example.com"


def test_a_failed_email_is_tried_again(mail, monkeypatch):
    addressmail.save("me@example.com", "pw")

    def fail(state, msg):
        raise addressmail.MailError("no network")
    monkeypatch.setattr(addressmail, "_send", fail)
    addressmail.on_address(URL)
    monkeypatch.setattr(addressmail, "_send", lambda state, msg: mail.append(msg))
    addressmail.on_address(URL)
    assert len(mail) == 1


def test_the_email_holds_only_the_address_and_no_link_gmail_would_drop(mail):
    msg = addressmail.compose("me@example.com", URL)
    text = msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    assert "203.0.113.9:8443" in text and "203.0.113.9:8443" in html
    assert "://" not in text + html and "href" not in html
    assert "key" not in text.lower().replace("api key empty", "")


def test_only_secure_server_addresses_are_emailed(mail):
    addressmail.save("me@example.com", "pw")
    for bad in ("http://203.0.113.9:8000", "https://203.0.113.9:8443/x", "https://u@h:1", ""):
        addressmail.on_address(bad)
    assert mail == []


def test_turning_off_forgets_the_account(mail):
    addressmail.save("me@example.com", "pw")
    addressmail.turn_off()
    assert not addressmail.configured() and addressmail.email_address() == ""


# --- Any provider, and the password never gets out ----------------------------------------------

import logging
import smtplib
import ssl

SECRET = "abcdefghijklmnop"


class FakeServer:
    """Stands in for a mail server; records where the password went."""
    logins = []
    sent = []
    connects = []
    fail_login = None
    fail_send = None
    encrypt = True

    def __init__(self, host, port, timeout=None, context=None):
        FakeServer.connects.append((host, port, type(self).__name__))
        self.host, self.port = host, port
        self.sock = ssl.SSLSocket.__new__(ssl.SSLSocket) if context and self.encrypt else object()

    def starttls(self, context=None):
        if not FakeServer.encrypt:
            raise smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")
        self.sock = ssl.SSLSocket.__new__(ssl.SSLSocket)

    esmtp_features = {"auth": "PLAIN LOGIN XOAUTH2"}
    auth_tries = 0

    def ehlo_or_helo_if_needed(self):
        pass

    def auth_plain(self, challenge=None):
        return ""

    auth_login = auth_plain

    def auth(self, method, authobject, initial_response_ok=True):
        FakeServer.auth_tries += 1
        self.login(self.user, self.password)

    def login(self, user, password):
        if FakeServer.fail_login:
            raise FakeServer.fail_login
        FakeServer.logins.append((self.host, self.port, user, password))

    def send_message(self, msg):
        if FakeServer.fail_send:
            raise FakeServer.fail_send
        FakeServer.sent.append(msg)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeSSL(FakeServer):
    pass


class FakePlain(FakeServer):
    def __init__(self, host, port, timeout=None, context=None):
        super().__init__(host, port, timeout)
        self.sock = object()


@pytest.fixture
def smtp(tmp_path, monkeypatch):
    monkeypatch.setattr(addressmail, "PATH", tmp_path / "address_mail.json")
    monkeypatch.setattr(addressmail.smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(addressmail.smtplib, "SMTP", FakePlain)
    monkeypatch.setattr(addressmail, "_mail_hosts", lambda domain: [])
    for name in ("logins", "sent", "connects"):
        setattr(FakeServer, name, [])
    FakeServer.auth_tries = 0
    FakeServer.fail_login = FakeServer.fail_send = None
    FakeServer.encrypt = True
    return FakeServer


@pytest.mark.parametrize("email,server", [
    ("me@gmail.com", ("smtp.gmail.com", 465)),
    ("me@hotmail.com", ("smtp-mail.outlook.com", 587)),
    ("me@outlook.com", ("smtp-mail.outlook.com", 587)),
    ("me@yahoo.ca", ("smtp.mail.yahoo.com", 465)),
    ("me@icloud.com", ("smtp.mail.me.com", 587)),
    ("me@aol.com", ("smtp.aol.com", 465)),
])
def test_common_providers_are_found(smtp, email, server):
    addressmail.save(email, SECRET)
    addressmail.send_test(URL)
    assert smtp.logins == [(*server, email, SECRET)]


def test_a_domain_hosted_by_a_known_provider_is_found(smtp, monkeypatch):
    monkeypatch.setattr(addressmail, "_mail_hosts", lambda d: ["aspmx.l.google.com"])
    addressmail.save("me@myfamily.ca", SECRET)
    addressmail.send_test(URL)
    assert smtp.logins[0][:2] == ("smtp.gmail.com", 465)


def test_an_unknown_provider_is_never_guessed(smtp, monkeypatch):
    # A mistyped domain's server could be anyone's: the password must not go there
    monkeypatch.setattr(addressmail, "_mail_hosts", lambda d: ["mx.gmial.com"])
    addressmail.save("me@gmial.com", SECRET)
    with pytest.raises(addressmail.MailError, match="Mail server"):
        addressmail.send_test(URL)
    assert smtp.connects == [] and smtp.logins == []


def test_a_typed_mail_server_is_used(smtp):
    addressmail.save("me@myisp.ca", SECRET, server="smtp.myisp.ca:587")
    addressmail.send_test(URL)
    assert smtp.logins == [("smtp.myisp.ca", 587, "me@myisp.ca", SECRET)]
    assert addressmail.server_setting() == "smtp.myisp.ca:587"


def test_a_bad_mail_server_is_turned_down_before_saving(smtp):
    with pytest.raises(addressmail.MailError):
        addressmail.save("me@myisp.ca", SECRET, server="http://evil/x")
    assert not addressmail.configured()


def test_the_password_is_never_sent_unencrypted(smtp):
    smtp.encrypt = False
    addressmail.save("me@myisp.ca", SECRET, server="smtp.myisp.ca:587")
    with pytest.raises(addressmail.MailError) as e:
        addressmail.send_test(URL)
    assert smtp.logins == [] and SECRET not in str(e.value)


def test_it_can_be_sent_to_a_hotmail_address(smtp):
    addressmail.save("me@gmail.com", SECRET, to="me@hotmail.com")
    addressmail.send_test(URL)
    assert smtp.sent[0]["From"] == "me@gmail.com" and smtp.sent[0]["To"] == "me@hotmail.com"
    assert addressmail.recipient() == "me@hotmail.com"


def test_microsoft_turning_the_password_down_explains_what_to_do(smtp):
    smtp.fail_login = smtplib.SMTPAuthenticationError(
        535, b"5.7.139 Authentication unsuccessful, basic authentication is disabled.")
    addressmail.save("me@hotmail.com", SECRET)
    with pytest.raises(addressmail.MailError, match="Send to"):
        addressmail.send_test(URL)


def test_a_refused_password_is_reported_not_hidden_by_a_retry(smtp):
    # Gmail hangs up when a second sign-in method is tried after a refusal
    smtp.fail_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted.")
    addressmail.save("me@gmail.com", SECRET)
    with pytest.raises(addressmail.MailError, match="Gmail didn.t accept the app password"):
        addressmail.send_test(URL)
    assert smtp.auth_tries == 1


def test_the_password_never_appears_in_errors_or_the_log(smtp, caplog):
    import base64
    b64 = base64.b64encode(f"\0me@gmail.com\0{SECRET}".encode()).decode()
    smtp.fail_send = smtplib.SMTPDataError(554, f"rejected {SECRET} {b64} AUTH PLAIN {b64}".encode())
    addressmail.save("me@gmail.com", SECRET)
    with pytest.raises(addressmail.MailError) as e:
        addressmail.send_test(URL)
    assert SECRET not in str(e.value) and b64 not in str(e.value)
    caplog.set_level(logging.DEBUG)
    addressmail.on_address("https://203.0.113.20:8443")
    assert SECRET not in caplog.text and b64 not in caplog.text
    assert "Couldn't email" in caplog.text


def test_a_new_account_needs_its_own_password(smtp):
    addressmail.save("me@gmail.com", SECRET)
    addressmail.save("other@gmail.com")
    assert not addressmail.configured()
    addressmail.save("other@gmail.com", SECRET)
    addressmail.save("other@gmail.com", to="x@hotmail.com")  # same account: password kept
    assert addressmail.configured()


def test_the_email_has_a_qr_picture_of_only_the_address(mail, monkeypatch):
    made = []
    real = addressmail.address_qr_png
    monkeypatch.setattr(addressmail, "address_qr_png", lambda a: made.append(a) or real(a))
    msg = addressmail.compose("me@example.com", URL)
    assert made == ["203.0.113.9:8443"]
    pictures = [p for p in msg.iter_attachments() if p.get_content_type() == "image/png"]
    assert len(pictures) == 1 and pictures[0].get_content().startswith(b"\x89PNG")
