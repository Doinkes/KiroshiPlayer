"""Доверие TLS: certifi вместе с системными сертификатами Windows.

``requests`` проверяет HTTPS по бандлу ``certifi``. В нём есть только
публичные корни Mozilla, поэтому корпоративный прокси, антивирус с
TLS-инспекцией или НУЦ Минцифры, установленные в хранилище Windows,
не принимаются. Из исходников проблема часто незаметна: в окружении
Python может стоять ``pip-system-certs`` или другой патч, а в собранном
EXE такие ``.pth``-хуки не выполняются. Здесь собираем общий PEM из
``certifi`` и системных корней и подключаем его для ``requests``/``ssl``.
"""

from __future__ import annotations

import logging
import os
import ssl
import sys
import uuid
from pathlib import Path

from app.config import CACHE_DIR

logger = logging.getLogger("kiroshi.tls")

CA_BUNDLE_PATH = CACHE_DIR / "ca-bundle.pem"
WINDOWS_STORES = ("ROOT", "CA")
BUNDLE_ENV_NAMES = (
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SSL_CERT_FILE",
)


def system_certificates() -> list[bytes]:
    """Уникальные DER-сертификаты из системных хранилищ Windows."""
    if sys.platform != "win32":
        return []
    certificates: list[bytes] = []
    seen: set[bytes] = set()
    for store in WINDOWS_STORES:
        try:
            entries = ssl.enum_certificates(store)
        except (AttributeError, OSError, ssl.SSLError) as exc:
            logger.warning("системные сертификаты %s: %s", store, exc)
            continue
        for entry in entries:
            try:
                der, encoding, _trust = entry
            except (TypeError, ValueError):
                continue
            if encoding != "x509_asn" or not der or der in seen:
                continue
            seen.add(der)
            certificates.append(der)
    return certificates


def build_ca_bundle(target: Path = CA_BUNDLE_PATH) -> Path | None:
    """Собирает PEM из certifi и системных корней.

    Возвращает путь к готовому бандлу или ``None``, если собрать не удалось.
    """
    try:
        import certifi
    except Exception as exc:  # noqa: BLE001
        logger.warning("certifi недоступен: %s", exc)
        return None
    try:
        base = Path(certifi.where()).read_bytes()
    except OSError as exc:
        logger.warning("не удалось прочитать certifi: %s", exc)
        return None

    chunks = [base.rstrip(b"\r\n") + b"\n"]
    for der in system_certificates():
        try:
            pem = ssl.DER_cert_to_PEM_cert(der)
        except ValueError:
            continue
        chunks.append(pem.rstrip().encode("ascii") + b"\n")
    data = b"".join(chunks)

    try:
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            try:
                if target.read_bytes() == data:
                    return target
            except OSError:
                pass
        tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    except OSError as exc:
        logger.warning("не удалось записать CA-бандл: %s", exc)
        return None
    return target


def configure_tls_trust(target: Path = CA_BUNDLE_PATH) -> Path | None:
    """Подключает certifi + системные корни, если свой бандл не задан."""
    for name in BUNDLE_ENV_NAMES:
        value = str(os.environ.get(name) or "").strip()
        if value and Path(value).is_file():
            logger.info("TLS: используется %s=%s", name, value)
            return Path(value)
    if sys.platform != "win32":
        return None
    path = build_ca_bundle(target)
    if path is None:
        logger.info("TLS: остаёмся на certifi")
        return None
    for name in BUNDLE_ENV_NAMES:
        os.environ[name] = str(path)
    logger.info("TLS: certifi + системные сертификаты Windows")
    return path
