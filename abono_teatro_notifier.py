#!/usr/bin/env python3
"""Check a theater subscription page and email when it changes.

Usage example:
  SMTP_HOST=smtp.example.com SMTP_PORT=587 SMTP_USER=user SMTP_PASSWORD=pass \
  SMTP_FROM=alerts@example.com SMTP_TO=me@example.com \
  python abono_teatro_notifier.py --url "https://example.com/abono"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.request
from email.message import EmailMessage
from typing import Iterable


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Notify by email when a web page changes."
    )
    parser.add_argument("--url", required=True, help="URL to monitor")
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional path to a .env-style file with SMTP_* variables",
    )
    parser.add_argument(
        "--state-file",
        default=".abono_teatro_state.json",
        help="Path to store the last seen hash",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=20,
        help="Timeout in seconds for the HTTP request",
    )
    parser.add_argument(
        "--user-agent",
        default="AbonoTeatroNotifier/1.0 (+https://example.com)",
        help="User-Agent header to send",
    )
    parser.add_argument(
        "--content-regex",
        default=None,
        help="Optional regex to extract relevant content before hashing",
    )
    return parser.parse_args()


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_env_file(path: str) -> None:
    if not path:
        return
    if not os.path.exists(path):
        raise FileNotFoundError(f"Env file not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = value


def save_state(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)


def fetch_content(url: str, timeout: int, user_agent: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def normalize_content(content: str) -> str:
    return re.sub(r"\s+", " ", content).strip()


def extract_with_regex(content: str, pattern: str | None) -> str:
    if not pattern:
        return content
    match = re.search(pattern, content, re.DOTALL | re.IGNORECASE)
    if not match:
        raise ValueError("Regex pattern did not match the page content.")
    if match.groups():
        return "\n".join(match.groups())
    return match.group(0)


def compute_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_recipients(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [email.strip() for email in raw.split(",") if email.strip()]


def send_email(subject: str, body: str, recipients: Iterable[str]) -> None:
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = int(os.environ.get("SMTP_PORT", "0"))
    smtp_user = os.environ.get("SMTP_USER")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    smtp_from = os.environ.get("SMTP_FROM")
    smtp_to = list(recipients)

    if not smtp_host or not smtp_port or not smtp_from or not smtp_to:
        missing = [
            name
            for name, value in {
                "SMTP_HOST": smtp_host,
                "SMTP_PORT": smtp_port or None,
                "SMTP_FROM": smtp_from,
                "SMTP_TO": ",".join(smtp_to),
            }.items()
            if not value
        ]
        raise RuntimeError(
            f"Missing required SMTP configuration: {', '.join(missing)}"
        )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = smtp_from
    message["To"] = ", ".join(smtp_to)
    message.set_content(body)

    use_ssl = os.environ.get("SMTP_SSL", "false").lower() == "true"
    use_tls = os.environ.get("SMTP_TLS", "true").lower() == "true"

    if use_ssl:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context) as server:
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(message)
        return

    with smtplib.SMTP(smtp_host, smtp_port) as server:
        if use_tls:
            server.starttls(context=ssl.create_default_context())
        if smtp_user and smtp_password:
            server.login(smtp_user, smtp_password)
        server.send_message(message)


def build_email(url: str, previous_hash: str, current_hash: str) -> tuple[str, str]:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    subject_prefix = os.environ.get("SUBJECT_PREFIX", "[Abono Teatro]")
    subject = f"{subject_prefix} Cambio detectado"
    body = (
        f"Se detectó un cambio en la web monitoreada.\n\n"
        f"URL: {url}\n"
        f"Fecha: {timestamp}\n"
        f"Hash anterior: {previous_hash}\n"
        f"Hash actual: {current_hash}\n"
    )
    return subject, body


def main() -> int:
    args = parse_args()
    try:
        load_env_file(args.env_file)
    except Exception as exc:
        print(f"Error al cargar el archivo de entorno: {exc}", file=sys.stderr)
        return 1
    recipients = load_recipients(os.environ.get("SMTP_TO"))
    state = load_state(args.state_file)

    try:
        content = fetch_content(args.url, args.timeout, args.user_agent)
    except Exception as exc:
        print(f"Error al descargar la página: {exc}", file=sys.stderr)
        return 1

    try:
        extracted = extract_with_regex(content, args.content_regex)
    except ValueError as exc:
        print(f"Error al aplicar el patrón: {exc}", file=sys.stderr)
        return 1

    normalized = normalize_content(extracted)
    current_hash = compute_hash(normalized)

    previous_hash = state.get("hash")
    if not previous_hash:
        state.update({"hash": current_hash, "url": args.url})
        save_state(args.state_file, state)
        print("Estado inicial guardado. No se envía correo en la primera ejecución.")
        return 0

    if previous_hash == current_hash:
        print("Sin cambios detectados.")
        return 0

    subject, body = build_email(args.url, previous_hash, current_hash)
    try:
        send_email(subject, body, recipients)
    except Exception as exc:
        print(f"Error al enviar el correo: {exc}", file=sys.stderr)
        return 1

    state.update({"hash": current_hash, "url": args.url})
    save_state(args.state_file, state)
    print("Cambio detectado y correo enviado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
