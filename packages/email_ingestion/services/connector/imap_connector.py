"""
imap_connector — polls an IMAP mailbox and returns unseen raw emails.

Connects via IMAP4_SSL, fetches all UNSEEN messages, marks them as SEEN,
then disconnects.  Returns a list of raw RFC 2822 byte strings.
"""

import imaplib
import logging

logger = logging.getLogger("strada.email_ingestion.imap")


class ImapConnectionError(Exception):
    pass


def fetch_unseen(config) -> list[bytes]:
    """
    Connect to IMAP, fetch all UNSEEN messages, mark as SEEN.

    Args:
        config: EmailIngestionConfig ORM instance (or any object with
                imap_host, imap_port, imap_user, imap_password, imap_folder)

    Returns:
        List of raw RFC 2822 email bytes.

    Raises:
        ImapConnectionError on authentication or connection failure.
    """
    host     = config.imap_host or ""
    port     = config.imap_port or 993
    user     = config.imap_user or ""
    password = config.imap_password or ""
    folder   = config.imap_folder or "INBOX"

    if not host or not user or not password:
        raise ImapConnectionError("IMAP credentials incomplete (host/user/password required)")

    try:
        mail = imaplib.IMAP4_SSL(host, port)
    except Exception as exc:
        raise ImapConnectionError(f"Cannot connect to {host}:{port} — {exc}") from exc

    try:
        status, _ = mail.login(user, password)
        if status != "OK":
            raise ImapConnectionError(f"IMAP login failed for {user}@{host}")

        status, _ = mail.select(folder)
        if status != "OK":
            raise ImapConnectionError(f"Cannot select folder '{folder}'")

        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            logger.debug("No unseen messages in %s/%s", host, folder)
            return []

        uid_list = data[0].split()
        logger.info("Found %d unseen message(s) in %s/%s", len(uid_list), host, folder)

        raw_emails: list[bytes] = []
        for uid in uid_list:
            try:
                status, msg_data = mail.fetch(uid, "(RFC822)")
                if status != "OK" or not msg_data:
                    logger.warning("Failed to fetch UID %s", uid)
                    continue
                for response_part in msg_data:
                    if isinstance(response_part, tuple):
                        raw_emails.append(response_part[1])
                # Mark as seen
                mail.store(uid, "+FLAGS", "\\Seen")
            except Exception as exc:
                logger.warning("Error fetching UID %s: %s", uid, exc)
                continue

        return raw_emails

    finally:
        try:
            mail.logout()
        except Exception as _e:
            logger.debug("imap logout failed (non-blocking): %s", _e)


def test_connection(config) -> tuple[bool, str]:
    """
    Test IMAP credentials without fetching messages.

    Returns (ok: bool, message: str).
    """
    try:
        host     = config.imap_host or ""
        port     = config.imap_port or 993
        user     = config.imap_user or ""
        password = config.imap_password or ""
        folder   = config.imap_folder or "INBOX"

        mail = imaplib.IMAP4_SSL(host, port)
        status, _ = mail.login(user, password)
        if status != "OK":
            mail.logout()
            return False, f"Authentication failed for {user}"
        status, data = mail.select(folder)
        if status != "OK":
            mail.logout()
            return False, f"Cannot access folder '{folder}'"
        # Count messages
        status2, data2 = mail.search(None, "ALL")
        count = len(data2[0].split()) if status2 == "OK" and data2[0] else 0
        mail.logout()
        return True, f"Connected successfully — {count} message(s) in {folder}"
    except ImapConnectionError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"Connection error: {exc}"
