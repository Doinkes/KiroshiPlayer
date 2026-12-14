"""Вывод звука через BASS (DirectSound / WASAPI / ASIO).

Qt Multimedia умеет только WASAPI, поэтому для выбора DirectSound и ASIO
используется BASS: bass.dll (DirectSound), basswasapi.dll, bassasio.dll,
bassflac.dll и bass_fx.dll (темп без изменения высоты тона).
"""

from __future__ import annotations

import ctypes
import itertools
import os
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

BASS_SAMPLE_FLOAT = 0x100
BASS_STREAM_DECODE = 0x200000
BASS_UNICODE = 0x80000000
BASS_POS_BYTE = 0
BASS_POS_FLUSH = 0x1000000
BASS_SYNC_END = 2
_QWORD_ERROR = (1 << 64) - 1
BASS_ATTRIB_FREQ = 1
BASS_ATTRIB_VOL = 2
BASS_ATTRIB_VOLDSP = 19
BASS_ATTRIB_TEMPO = 0x10000
BASS_ATTRIB_TEMPO_OPTION_USE_AA_FILTER = 0x10010
BASS_ATTRIB_TEMPO_OPTION_AA_FILTER_LENGTH = 0x10011
BASS_ATTRIB_TEMPO_OPTION_USE_QUICKALGO = 0x10012
BASS_FX_FREESOURCE = 0x10000
BASS_FX_TEMPO_ALGO_SHANNON = 0x800
BASS_WASAPI_EXCLUSIVE = 1
BASS_WASAPI_AUTOFORMAT = 2
BASS_CONFIG_NET_BUFFER = 12
BASS_CONFIG_UNICODE = 42
BASS_DEVICE_INPUT = 0x10
BASS_DEVICE_LOOPBACK = 0x8
STREAMFILE_BUFFER = 1

_DEVICE_HINT = "bass"


class BassError(RuntimeError):
    def __init__(self, code: int, action: str = "") -> None:
        self.code = int(code)
        text = f"BASS: ошибка {self.code}"
        if action:
            text = f"{action}: {text}"
        super().__init__(text)


class _DeviceInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("driver", ctypes.c_char_p),
        ("flags", wintypes.DWORD),
    ]


class _WasapiDeviceInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("id", ctypes.c_char_p),
        ("type", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("minperiod", ctypes.c_float),
        ("defperiod", ctypes.c_float),
        ("mixfreq", wintypes.DWORD),
        ("mixchans", wintypes.DWORD),
    ]


class _AsioDeviceInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("driver", ctypes.c_char_p),
    ]


_SYNCPROC = ctypes.WINFUNCTYPE(
    None, wintypes.DWORD, wintypes.DWORD, ctypes.c_ulonglong, ctypes.c_void_p
)
_FILECLOSEPROC = ctypes.WINFUNCTYPE(None, ctypes.c_void_p)
_FILELENPROC = ctypes.WINFUNCTYPE(ctypes.c_ulonglong, ctypes.c_void_p)
_FILEREADPROC = ctypes.WINFUNCTYPE(
    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
)
_FILESEEKPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, ctypes.c_ulonglong, ctypes.c_void_p
)


class _FileProcs(ctypes.Structure):
    _fields_ = [
        ("close", _FILECLOSEPROC),
        ("length", _FILELENPROC),
        ("read", _FILEREADPROC),
        ("seek", _FILESEEKPROC),
    ]


class _UrlStreamReader:
    """Потоковое чтение интернет-радио для декодирующего канала BASS.

    BASS_StreamCreateURL не отдаёт decoding-канал для живых потоков,
    поэтому ASIO/WASAPI не могут его воспроизвести. Здесь данные качаются
    через requests и отдаются BASS_StreamCreateFileUser, который умеет
    создавать BASS_STREAM_DECODE.
    """

    def __init__(self, url: str) -> None:
        import requests

        self._response = requests.get(
            url,
            stream=True,
            timeout=(8, 30),
            headers={
                "User-Agent": "KiroshiPlayer/1.0",
                "Icy-MetaData": "0",
            },
        )
        self._response.raise_for_status()
        self._iterator = self._response.iter_content(64 * 1024)
        self._raw = bytearray()
        self._audio = bytearray()
        self._skip = 0
        self._position = 0
        try:
            self._metaint = max(
                0, int(self._response.headers.get("icy-metaint", "0"))
            )
        except (TypeError, ValueError):
            self._metaint = 0
        self._closed = False

    def _next_raw(self) -> bool:
        if self._closed:
            return False
        try:
            chunk = next(self._iterator)
        except StopIteration:
            self._closed = True
            return False
        except Exception:  # noqa: BLE001 - сеть могла оборваться
            self._closed = True
            return False
        if chunk:
            self._raw.extend(chunk)
        return True

    def _strip_metadata(self) -> None:
        """Убирает ICY-блоки, если сервер шлёт их без запроса."""
        while self._raw:
            if self._skip > 0:
                step = min(self._skip, len(self._raw))
                del self._raw[:step]
                self._skip -= step
                continue
            if self._metaint <= 0:
                self._audio.extend(self._raw)
                self._raw.clear()
                return
            step = min(self._metaint - self._position, len(self._raw))
            self._audio.extend(self._raw[:step])
            del self._raw[:step]
            self._position += step
            if self._position < self._metaint:
                return
            if not self._raw:
                return
            self._skip = self._raw[0] * 16
            del self._raw[:1]
            self._position = 0

    def read(self, length: int) -> bytes:
        while len(self._audio) < length and not self._closed:
            if not self._next_raw():
                break
            self._strip_metadata()
        data = bytes(self._audio[:length])
        del self._audio[: len(data)]
        return data

    def close(self) -> None:
        self._closed = True
        try:
            self._response.close()
        except Exception:  # noqa: BLE001
            pass


_URL_READERS: dict[int, _UrlStreamReader] = {}
_URL_READER_IDS = itertools.count(1)


def _url_close(user: int) -> None:
    reader = _URL_READERS.pop(int(user or 0), None)
    if reader is not None:
        reader.close()


def _url_length(_user: int) -> int:
    return 0


def _url_read(buffer, length, user) -> int:  # noqa: ANN001
    reader = _URL_READERS.get(int(user or 0))
    if reader is None:
        return 0
    data = reader.read(int(length))
    if not data:
        return 0
    ctypes.memmove(buffer, data, len(data))
    return len(data)


def _url_seek(_offset, _user) -> bool:  # noqa: ANN001
    return False


def _asset_dirs() -> list[Path]:
    dirs: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass) / _DEVICE_HINT)
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent / _DEVICE_HINT)
    dirs.append(Path(__file__).resolve().parent.parent / "third_party" / _DEVICE_HINT)
    return [path for path in dirs if (path / "bass.dll").is_file()]


def _bind(dll, name: str, restype, *argtypes) -> Any:  # noqa: ANN001
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


def _text(value: bytes | None) -> str:
    if not value:
        return ""
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode("cp1251", "replace")


def parse_device_key(key: str | None) -> tuple[str, str]:
    """Разбирает ключ ``wasapi:<id>`` / ``wasapi-ex:<id>`` / ``ds:<guid>`` / ``asio:<driver>``."""
    raw = str(key or "")
    if ":" in raw:
        mode, value = raw.split(":", 1)
        if mode in {"ds", "wasapi", "wasapi-ex", "asio"}:
            return mode, value
    return "wasapi", "-1"


class BassEngine:
    """Плеер BASS с переключением DirectSound / WASAPI / ASIO."""

    def __init__(self) -> None:
        self.bass = None
        self.wasapi = None
        self.asio = None
        self.flac_loaded = False
        self.fx = None
        self._available = False
        self._mode = "wasapi"
        self._device_index = -1
        self._device_key = ""
        self._bass_ready = False
        self._plugin_ready = False
        self._stream = 0
        self._source = 0
        self._tempo_stream = False
        self._url_reader_id = 0
        self._url_procs: _FileProcs | None = None
        self._volume = 0.7
        self._rate = 1.0
        self._playing = False
        self._paused = False
        self._ended = False
        self._sync = _SYNCPROC(self._on_end)
        self._load()

    # ------------------------------------------------------------- загрузка

    def _load(self) -> None:
        dirs = _asset_dirs()
        if not dirs:
            return
        folder = dirs[0]
        try:
            os.add_dll_directory(str(folder))
        except (AttributeError, OSError):
            pass
        try:
            bass = ctypes.WinDLL(str(folder / "bass.dll"))
        except OSError:
            return
        self.bass = bass
        _bind(bass, "BASS_Init", wintypes.BOOL, ctypes.c_int, wintypes.DWORD,
              wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)
        _bind(bass, "BASS_Free", wintypes.BOOL)
        _bind(bass, "BASS_SetConfig", wintypes.BOOL, wintypes.DWORD,
              wintypes.DWORD)
        _bind(bass, "BASS_GetConfig", wintypes.DWORD, wintypes.DWORD)
        _bind(bass, "BASS_ErrorGetCode", ctypes.c_int)
        _bind(bass, "BASS_GetDeviceInfo", wintypes.BOOL, wintypes.DWORD,
              ctypes.POINTER(_DeviceInfo))
        _bind(bass, "BASS_StreamCreateFile", wintypes.DWORD, wintypes.BOOL,
              ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_ulonglong,
              wintypes.DWORD)
        _bind(bass, "BASS_StreamCreateURL", wintypes.DWORD, ctypes.c_char_p,
              wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
              ctypes.c_void_p)
        _bind(bass, "BASS_StreamCreateFileUser", wintypes.DWORD,
              wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_FileProcs),
              ctypes.c_void_p)
        _bind(bass, "BASS_StreamFree", wintypes.BOOL, wintypes.DWORD)
        _bind(bass, "BASS_ChannelPlay", wintypes.BOOL, wintypes.DWORD,
              wintypes.BOOL)
        _bind(bass, "BASS_ChannelPause", wintypes.BOOL, wintypes.DWORD)
        _bind(bass, "BASS_ChannelStop", wintypes.BOOL, wintypes.DWORD)
        _bind(bass, "BASS_ChannelIsActive", wintypes.DWORD, wintypes.DWORD)
        _bind(bass, "BASS_ChannelSetPosition", wintypes.BOOL, wintypes.DWORD,
              ctypes.c_ulonglong, wintypes.DWORD)
        _bind(bass, "BASS_ChannelGetPosition", ctypes.c_ulonglong,
              wintypes.DWORD, wintypes.DWORD)
        _bind(bass, "BASS_ChannelGetLength", ctypes.c_ulonglong,
              wintypes.DWORD, wintypes.DWORD)
        _bind(bass, "BASS_ChannelBytes2Seconds", ctypes.c_double,
              wintypes.DWORD, ctypes.c_ulonglong)
        _bind(bass, "BASS_ChannelSeconds2Bytes", ctypes.c_ulonglong,
              wintypes.DWORD, ctypes.c_double)
        _bind(bass, "BASS_ChannelSetAttribute", wintypes.BOOL, wintypes.DWORD,
              wintypes.DWORD, ctypes.c_float)
        _bind(bass, "BASS_ChannelGetAttribute", wintypes.BOOL, wintypes.DWORD,
              wintypes.DWORD, ctypes.POINTER(ctypes.c_float))
        _bind(bass, "BASS_ChannelSetSync", wintypes.DWORD, wintypes.DWORD,
              wintypes.DWORD, ctypes.c_ulonglong, _SYNCPROC,
              ctypes.c_void_p)
        _bind(bass, "BASS_ChannelGetData", wintypes.DWORD, wintypes.DWORD,
              ctypes.c_void_p, wintypes.DWORD)
        _bind(bass, "BASS_PluginLoad", wintypes.DWORD, ctypes.c_void_p,
              wintypes.DWORD)
        try:
            bass.BASS_SetConfig(BASS_CONFIG_UNICODE, 1)
        except Exception:  # noqa: BLE001
            pass

        try:
            wasapi = ctypes.WinDLL(str(folder / "basswasapi.dll"))
            _bind(wasapi, "BASS_WASAPI_GetDeviceInfo", wintypes.BOOL,
                  wintypes.DWORD, ctypes.POINTER(_WasapiDeviceInfo))
            _bind(wasapi, "BASS_WASAPI_Init", wintypes.BOOL, ctypes.c_int,
                  wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                  ctypes.c_float, ctypes.c_float, ctypes.c_void_p,
                  ctypes.c_void_p)
            _bind(wasapi, "BASS_WASAPI_Free", wintypes.BOOL)
            _bind(wasapi, "BASS_WASAPI_Start", wintypes.BOOL)
            _bind(wasapi, "BASS_WASAPI_Stop", wintypes.BOOL, wintypes.BOOL)
            _bind(wasapi, "BASS_WASAPI_IsStarted", wintypes.BOOL)
            self.wasapi = wasapi
        except OSError:
            self.wasapi = None

        try:
            asio = ctypes.WinDLL(str(folder / "bassasio.dll"))
            _bind(asio, "BASS_ASIO_GetDeviceInfo", wintypes.BOOL,
                  wintypes.DWORD, ctypes.POINTER(_AsioDeviceInfo))
            _bind(asio, "BASS_ASIO_ErrorGetCode", ctypes.c_int)
            _bind(asio, "BASS_ASIO_Init", wintypes.BOOL, ctypes.c_int,
                  wintypes.DWORD)
            _bind(asio, "BASS_ASIO_Free", wintypes.BOOL)
            _bind(asio, "BASS_ASIO_Start", wintypes.BOOL, wintypes.DWORD,
                  wintypes.DWORD)
            _bind(asio, "BASS_ASIO_Stop", wintypes.BOOL)
            _bind(asio, "BASS_ASIO_IsStarted", wintypes.BOOL)
            _bind(asio, "BASS_ASIO_ChannelEnableBASS", wintypes.BOOL,
                  wintypes.BOOL, wintypes.DWORD, wintypes.DWORD,
                  wintypes.BOOL)
            self.asio = asio
        except OSError:
            self.asio = None

        try:
            fx = ctypes.WinDLL(str(folder / "bass_fx.dll"))
            _bind(fx, "BASS_FX_TempoCreate", wintypes.DWORD, wintypes.DWORD,
                  wintypes.DWORD)
            self.fx = fx
        except OSError:
            self.fx = None

        flac = folder / "bassflac.dll"
        if flac.is_file():
            try:
                self.flac_loaded = bool(
                    bass.BASS_PluginLoad(
                        ctypes.c_wchar_p(str(flac)), BASS_UNICODE
                    )
                )
            except Exception:  # noqa: BLE001
                self.flac_loaded = False
        self._available = True

    @property
    def available(self) -> bool:
        return self._available

    def _error(self, action: str) -> BassError:
        try:
            code = int(self.bass.BASS_ErrorGetCode())
        except Exception:  # noqa: BLE001
            code = -1
        return BassError(code, action)

    def _asio_error(self, action: str) -> BassError:
        try:
            code = int(self.asio.BASS_ASIO_ErrorGetCode())
        except Exception:  # noqa: BLE001
            code = -1
        return BassError(code, action)

    # ------------------------------------------------------------- устройства

    def _wasapi_devices(
        self, exclusive: bool = False
    ) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        if self.wasapi is None:
            return result
        prefix = "wasapi-ex" if exclusive else "wasapi"
        group = "WASAPI Exclusive" if exclusive else "WASAPI"
        index = 0
        while index < 64:
            info = _WasapiDeviceInfo()
            if not self.wasapi.BASS_WASAPI_GetDeviceInfo(
                index, ctypes.byref(info)
            ):
                break
            flags = int(info.flags)
            if not (flags & BASS_DEVICE_INPUT) and not (
                flags & BASS_DEVICE_LOOPBACK
            ):
                name = _text(info.name) or f"WASAPI {index}"
                endpoint = _text(info.id)
                key = (
                    f"{prefix}:{endpoint}"
                    if endpoint
                    else f"{prefix}:{index}"
                )
                result.append(
                    {
                        "key": key,
                        "group": group,
                        "name": name,
                        "enabled": bool(flags & 1),
                        "index": index,
                    }
                )
            index += 1
        return result

    def _ds_devices(self) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        index = 0
        while index < 64:
            info = _DeviceInfo()
            if not self.bass.BASS_GetDeviceInfo(
                index, ctypes.byref(info)
            ):
                break
            if index > 1:
                name = _text(info.name) or f"DirectSound {index}"
                driver = _text(info.driver)
                key = f"ds:{driver}" if driver else f"ds:{index}"
                result.append(
                    {
                        "key": key,
                        "group": "DirectSound",
                        "name": name,
                        "enabled": bool(int(info.flags) & 1),
                        "index": index,
                    }
                )
            index += 1
        return result

    def _asio_devices(self) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        if self.asio is None:
            return result
        index = 0
        while index < 32:
            info = _AsioDeviceInfo()
            if not self.asio.BASS_ASIO_GetDeviceInfo(
                index, ctypes.byref(info)
            ):
                break
            name = _text(info.name) or f"ASIO {index}"
            driver = _text(info.driver)
            key = f"asio:{driver}" if driver else f"asio:{index}"
            result.append(
                {
                    "key": key,
                    "group": "ASIO",
                    "name": name,
                    "enabled": True,
                    "index": index,
                }
            )
            index += 1
        return result

    def devices(self) -> list[dict[str, str]]:
        if not self._available:
            return []
        items: list[dict[str, str]] = []
        items.extend(self._wasapi_devices())
        items.extend(self._wasapi_devices(exclusive=True))
        items.extend(self._ds_devices())
        items.extend(self._asio_devices())
        return items

    # --------------------------------------------------------------- вывод

    def _free_plugin(self) -> None:
        if not self._plugin_ready:
            return
        try:
            if self._mode in {"wasapi", "wasapi-ex"} and self.wasapi is not None:
                self.wasapi.BASS_WASAPI_Stop(True)
                self.wasapi.BASS_WASAPI_Free()
            elif self._mode == "asio" and self.asio is not None:
                self.asio.BASS_ASIO_Stop()
                self.asio.BASS_ASIO_Free()
        except Exception:  # noqa: BLE001
            pass
        self._plugin_ready = False

    def _free_stream(self) -> None:
        reader_id = int(getattr(self, "_url_reader_id", 0) or 0)
        if reader_id:
            # Закрываем сеть до StreamFree, чтобы заблокированное чтение
            # не задерживало остановку потока.
            reader = _URL_READERS.get(reader_id)
            if reader is not None:
                reader.close()
        if self._stream:
            # При неудачном TempoCreate здесь остаётся исходный playing stream.
            # Его тоже нужно освободить, иначе DirectSound продолжит играть.
            try:
                self.bass.BASS_StreamFree(self._stream)
            except Exception:  # noqa: BLE001
                pass
        if reader_id:
            reader = _URL_READERS.pop(reader_id, None)
            if reader is not None:
                reader.close()
            self._url_reader_id = 0
            self._url_procs = None
        self._stream = 0
        self._source = 0
        self._tempo_stream = False

    def _free_output(self) -> None:
        self._free_plugin()
        self._free_stream()
        if self._bass_ready:
            try:
                self.bass.BASS_Free()
            except Exception:  # noqa: BLE001
                pass
            self._bass_ready = False

    def _resolve_device_index(self, mode: str, token: str) -> int:
        """Индекс BASS по стабильному ключу или старому номеру."""
        try:
            return int(token)
        except ValueError:
            pass
        sources = {
            "wasapi": self._wasapi_devices,
            "wasapi-ex": lambda: self._wasapi_devices(exclusive=True),
            "ds": self._ds_devices,
            "asio": self._asio_devices,
        }
        for item in sources.get(mode, lambda: [])():
            if item.get("key") == f"{mode}:{token}":
                return int(item.get("index", -1))
        if mode == "ds":
            return 1
        if mode == "asio":
            return 0
        return -1

    def _desired_mode(self, _is_url: bool = False) -> str:
        """Возвращает выбранный вывод для локальных файлов и потоков."""
        mode, _token = parse_device_key(self._device_key)
        return mode if mode in {"wasapi", "wasapi-ex", "asio"} else "ds"

    def _init_output(self, _is_url: bool = False) -> None:
        mode, token = parse_device_key(self._device_key)
        if mode not in {"wasapi", "wasapi-ex", "asio"}:
            mode = "ds"
        index = self._resolve_device_index(mode, token)
        self._mode = mode
        self._device_index = index
        device = index if mode == "ds" else 0
        if not self.bass.BASS_Init(device, 44100, 0, None, None):
            if not self.bass.BASS_Init(-1, 44100, 0, None, None):
                raise self._error("не удалось открыть устройство")
        self._bass_ready = True

    def set_device(self, key: str | None) -> None:
        new_key = str(key or "")
        if new_key == self._device_key:
            return
        self._device_key = new_key
        if self._bass_ready:
            self._free_output()

    # --------------------------------------------------------------- треки

    def open(self, source: str, start: float = 0.0, is_url: bool = False) -> None:
        if not self._available:
            raise BassError(-1, "BASS не загружен")
        # Сначала останавливаем ASIO/WASAPI, чтобы драйвер не читал
        # освобождаемый decoding-поток.
        self._free_plugin()
        self._free_stream()
        if not self._bass_ready or self._mode != self._desired_mode(is_url):
            if self._bass_ready:
                self._free_output()
            self._init_output(is_url)
        self._create_stream(source, is_url)
        self._apply_volume()
        self._apply_rate()
        self.bass.BASS_ChannelSetSync(
            self._stream, BASS_SYNC_END, 0, self._sync, None
        )
        self._ended = False
        self._paused = False
        if start > 0 and not is_url:
            self.seek(start)
        self._start_output()
        self._playing = True

    def _open_stream(self, source: str, is_url: bool, decode: bool) -> int:
        flags = (BASS_STREAM_DECODE | BASS_SAMPLE_FLOAT) if decode else 0
        if is_url:
            return int(
                self.bass.BASS_StreamCreateURL(
                    source.encode("utf-8"), flags, 0, None, None
                )
            )
        return int(
            self.bass.BASS_StreamCreateFile(
                False,
                ctypes.c_wchar_p(source),
                0,
                0,
                BASS_UNICODE | flags,
            )
        )

    def _open_url_stream(self, source: str) -> int:
        """Открывает интернет-поток как decoding-канал для WASAPI/ASIO."""
        try:
            reader = _UrlStreamReader(source)
        except Exception as exc:  # noqa: BLE001
            raise BassError(
                -1, f"не удалось открыть поток: {exc}"
            ) from exc
        reader_id = next(_URL_READER_IDS)
        _URL_READERS[reader_id] = reader
        procs = _FileProcs(
            _FILECLOSEPROC(_url_close),
            _FILELENPROC(_url_length),
            _FILEREADPROC(_url_read),
            _FILESEEKPROC(_url_seek),
        )
        self._url_procs = procs
        old_buffer = 0
        try:
            old_buffer = int(self.bass.BASS_GetConfig(BASS_CONFIG_NET_BUFFER))
            if old_buffer <= 0 or old_buffer > 2500:
                self.bass.BASS_SetConfig(BASS_CONFIG_NET_BUFFER, 2500)
        except Exception:  # noqa: BLE001
            old_buffer = 0
        try:
            handle = int(
                self.bass.BASS_StreamCreateFileUser(
                    STREAMFILE_BUFFER,
                    BASS_STREAM_DECODE | BASS_SAMPLE_FLOAT,
                    ctypes.byref(procs),
                    ctypes.c_void_p(reader_id),
                )
            )
            error = int(self.bass.BASS_ErrorGetCode())
        finally:
            if old_buffer > 0:
                try:
                    self.bass.BASS_SetConfig(
                        BASS_CONFIG_NET_BUFFER, old_buffer
                    )
                except Exception:  # noqa: BLE001
                    pass
        if not handle:
            _URL_READERS.pop(reader_id, None)
            reader.close()
            self._url_procs = None
            raise BassError(error, "не удалось открыть поток")
        self._url_reader_id = reader_id
        return handle

    def _create_stream(self, source: str, is_url: bool) -> None:
        # TempoCreate принимает только decoding source. В DS сам tempo-stream
        # остаётся playable, а для WASAPI/ASIO продолжает декодироваться.
        # Для сетевых потоков темпинг не нужен и часто не поддерживается.
        use_tempo = self.fx is not None and not is_url
        if is_url and self._mode in {"wasapi", "wasapi-ex", "asio"}:
            handle = self._open_url_stream(source)
        else:
            decode = use_tempo or self._mode != "ds"
            handle = self._open_stream(source, is_url, decode)
        if not handle:
            raise self._error("не удалось открыть файл")
        self._source = int(handle)
        self._stream = int(handle)
        self._tempo_stream = False
        if use_tempo:
            fx_flags = (
                BASS_FX_FREESOURCE
                | BASS_FX_TEMPO_ALGO_SHANNON
                | BASS_SAMPLE_FLOAT
            )
            if self._mode != "ds":
                fx_flags |= BASS_STREAM_DECODE
            tempo = int(self.fx.BASS_FX_TempoCreate(self._stream, fx_flags))
            if tempo:
                self._stream = tempo
                self._tempo_stream = True
                self._configure_tempo()
                return
            # Некоторые потоки (особенно интернет-радио) не принимают
            # TempoCreate. Играем исходный поток без изменения темпа.
            self.bass.BASS_StreamFree(self._stream)
            self._source = 0
            self._stream = 0
            fallback = self._open_stream(
                source, is_url, self._mode != "ds"
            )
            if not fallback:
                raise self._error("не удалось открыть файл")
            self._source = int(fallback)
            self._stream = int(fallback)

    def _configure_tempo(self) -> None:
        if not self._stream or self.fx is None:
            return
        for attribute, value in (
            (BASS_ATTRIB_TEMPO_OPTION_USE_AA_FILTER, 1.0),
            (BASS_ATTRIB_TEMPO_OPTION_AA_FILTER_LENGTH, 64.0),
            (BASS_ATTRIB_TEMPO_OPTION_USE_QUICKALGO, 0.0),
        ):
            self.bass.BASS_ChannelSetAttribute(
                self._stream, attribute, value
            )

    def _start_output(self) -> None:
        if self._mode == "ds":
            if not self.bass.BASS_ChannelPlay(self._stream, False):
                raise self._error("не удалось запустить воспроизведение")
            return
        if self._mode in {"wasapi", "wasapi-ex"}:
            if self.wasapi is None:
                raise BassError(-1, "WASAPI-плагин не найден")
            device = self._device_index if self._device_index >= 0 else -1
            flags = BASS_WASAPI_AUTOFORMAT
            if self._mode == "wasapi-ex":
                flags |= BASS_WASAPI_EXCLUSIVE
            if not self.wasapi.BASS_WASAPI_Init(
                device,
                0,
                0,
                flags,
                0.25,
                0.05,
                ctypes.c_void_p(-1),
                ctypes.c_void_p(self._stream),
            ):
                raise self._error("не удалось открыть WASAPI")
            self._plugin_ready = True
            if not self.wasapi.BASS_WASAPI_Start():
                raise self._error("не удалось запустить WASAPI")
            return
        if self.asio is None:
            raise BassError(-1, "ASIO-плагин не найден")
        if not self.asio.BASS_ASIO_Init(self._device_index, 0):
            raise self._asio_error("не удалось открыть ASIO")
        self._plugin_ready = True
        if not self.asio.BASS_ASIO_ChannelEnableBASS(
            False, 0, self._stream, True
        ):
            raise self._asio_error("не удалось включить каналы ASIO")
        if not self.asio.BASS_ASIO_Start(0, 0):
            raise self._asio_error("не удалось запустить ASIO")

    def _on_end(self, _handle, channel, _data, _user) -> None:  # noqa: ANN001
        if int(channel) != int(self._stream):
            # Синк от старого потока после переоткрытия устройства.
            return
        self._ended = True
        self._playing = False

    # -------------------------------------------------------------- команды

    def pause(self) -> None:
        if not self._stream or self._ended:
            return
        if self._mode == "ds":
            if not self.bass.BASS_ChannelPause(self._stream):
                raise self._error("не удалось поставить трек на паузу")
        elif self._mode in {"wasapi", "wasapi-ex"} and self.wasapi is not None:
            if not self.wasapi.BASS_WASAPI_Stop(False):
                raise self._error("не удалось остановить WASAPI")
        elif self._mode == "asio" and self.asio is not None:
            if not self.asio.BASS_ASIO_Stop():
                raise self._error("не удалось остановить ASIO")
        self._paused = True
        self._playing = False

    def resume(self) -> bool:
        if not self._stream or self._ended:
            return False
        if self._mode == "ds":
            if not self.bass.BASS_ChannelPlay(self._stream, False):
                raise self._error("не удалось возобновить воспроизведение")
        elif self._mode in {"wasapi", "wasapi-ex"} and self.wasapi is not None:
            if not self.wasapi.BASS_WASAPI_Start():
                raise self._error("не удалось возобновить WASAPI")
        elif self._mode == "asio" and self.asio is not None:
            if not self.asio.BASS_ASIO_Start(0, 0):
                raise self._error("не удалось возобновить ASIO")
        self._paused = False
        self._playing = True
        return True

    def stop(self) -> None:
        self._playing = False
        self._paused = False
        self._ended = False
        self._free_plugin()
        self._free_stream()

    def shutdown(self) -> None:
        self.stop()
        if self._bass_ready:
            try:
                self.bass.BASS_Free()
            except Exception:  # noqa: BLE001
                pass
            self._bass_ready = False

    def seek(self, seconds: float) -> None:
        if not self._stream:
            return
        position = self.bass.BASS_ChannelSeconds2Bytes(
            self._stream, max(0.0, float(seconds))
        )
        if int(position) == _QWORD_ERROR:
            raise self._error("не удалось рассчитать позицию перемотки")
        # У WASAPI/ASIO звук идёт через декодирующий канал, поэтому буфер
        # устройства BASS сам не очищает: после перемотки ещё слышна старая
        # позиция. WASAPI останавливаем со сбросом буфера и запускаем обратно
        # после перескока, а BASS_POS_FLUSH очищает буферы декодера и эффектов.
        wasapi_active = bool(
            self._mode in {"wasapi", "wasapi-ex"}
            and self._plugin_ready
            and self.wasapi is not None
        )
        if wasapi_active:
            try:
                self.wasapi.BASS_WASAPI_Stop(True)
            except Exception:  # noqa: BLE001
                wasapi_active = False
        error: BassError | None = None
        try:
            if not self.bass.BASS_ChannelSetPosition(
                self._stream, position, BASS_POS_BYTE | BASS_POS_FLUSH
            ):
                error = self._error("не удалось перемотать трек")
        finally:
            if (
                wasapi_active
                and self._playing
                and not self._paused
                and not self.wasapi.BASS_WASAPI_Start()
            ):
                error = error or self._error("не удалось возобновить WASAPI")
        if error is not None:
            raise error

    def position(self) -> float:
        if not self._stream:
            return 0.0
        value = self.bass.BASS_ChannelGetPosition(self._stream, BASS_POS_BYTE)
        if int(value) == _QWORD_ERROR:
            raise self._error("не удалось прочитать позицию трека")
        seconds = float(
            self.bass.BASS_ChannelBytes2Seconds(self._stream, value)
        )
        if seconds < 0 or seconds != seconds:
            raise self._error("не удалось перевести позицию в секунды")
        return max(0.0, seconds)

    def duration(self) -> float:
        if not self._stream:
            return 0.0
        value = self.bass.BASS_ChannelGetLength(
            self._stream, BASS_POS_BYTE
        )
        if int(value) == _QWORD_ERROR:
            raise self._error("не удалось прочитать длительность трека")
        if value <= 0 and self._source and self._source != self._stream:
            value = self.bass.BASS_ChannelGetLength(
                self._source, BASS_POS_BYTE
            )
            if int(value) == _QWORD_ERROR:
                raise self._error("не удалось прочитать длительность трека")
        seconds = float(
            self.bass.BASS_ChannelBytes2Seconds(self._stream, value)
        )
        if seconds < 0 or seconds != seconds:
            raise self._error("не удалось перевести длительность в секунды")
        return max(0.0, seconds)

    def set_volume(self, value: float) -> None:
        self._volume = max(0.0, min(1.0, float(value)))
        self._apply_volume()

    def set_rate(self, value: float) -> None:
        self._rate = max(0.5, min(1.5, float(value)))
        self._apply_rate()

    def _apply_volume(self) -> None:
        if not self._stream:
            return
        # У декодируемого потока (WASAPI/ASIO) BASS_ATTRIB_VOL не
        # применяется — нужен DSP-вариант громкости.
        attribute = (
            BASS_ATTRIB_VOL if self._mode == "ds" else BASS_ATTRIB_VOLDSP
        )
        self.bass.BASS_ChannelSetAttribute(
            self._stream, attribute, self._volume
        )

    def _apply_rate(self) -> None:
        if not self._stream:
            return
        if self.fx is not None and self._tempo_stream:
            self.bass.BASS_ChannelSetAttribute(
                self._stream,
                BASS_ATTRIB_TEMPO,
                (self._rate - 1.0) * 100.0,
            )
        else:
            freq = ctypes.c_float()
            if self.bass.BASS_ChannelGetAttribute(
                self._stream, BASS_ATTRIB_FREQ, ctypes.byref(freq)
            ):
                base = float(freq.value) / max(0.01, self._rate)
                self.bass.BASS_ChannelSetAttribute(
                    self._stream, BASS_ATTRIB_FREQ, base * self._rate
                )

    @property
    def playing(self) -> bool:
        return bool(self._playing and not self._ended)

    @property
    def ended(self) -> bool:
        return bool(self._ended)

    def clear_ended(self) -> None:
        """Сбрасывает ложный конец трека (синк сработал раньше)."""
        self._ended = False
        self._playing = True

    @property
    def has_stream(self) -> bool:
        return bool(self._stream)


_ENGINE: BassEngine | None = None


def engine() -> BassEngine | None:
    global _ENGINE
    if _ENGINE is None:
        try:
            candidate = BassEngine()
        except Exception:  # noqa: BLE001
            return None
        _ENGINE = candidate if candidate.available else None
    return _ENGINE


def available() -> bool:
    return engine() is not None


def devices() -> list[dict[str, str]]:
    inst = engine()
    return inst.devices() if inst is not None else []
