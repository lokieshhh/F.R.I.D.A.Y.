"""Lightweight stdlib two-way WebSocket client linking FRIDAY and Electron 3D popup."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import socket
import struct
import threading

WS_HOST = "127.0.0.1"
WS_PORT = int(os.environ.get("FRIDAY_WS_PORT", "8765"))

_lock = threading.Lock()
_sock: socket.socket | None = None
_reader_started = False
_sender_started = False
_send_queue: queue.Queue[tuple[bool, bytes]] = queue.Queue(maxsize=64)

activate_event = threading.Event()
deactivate_event = threading.Event()
_on_interrupt_cb = None


def set_interrupt_callback(cb) -> None:
    """Register a callback (e.g. tts.stop + turn cancel) to run immediately on Ctrl+Space."""
    global _on_interrupt_cb
    _on_interrupt_cb = cb


def _close_sock() -> None:
    global _sock
    if _sock is not None:
        try:
            _sock.close()
        except OSError:
            pass
        _sock = None


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _read_server_frame(sock: socket.socket) -> str | None:
    """Read one unmasked server-to-client RFC 6455 frame."""
    header = _recv_exact(sock, 2)
    if not header:
        return None
    opcode = header[0] & 0x0F
    masked = bool(header[1] & 0x80)
    length = header[1] & 0x7F
    if length == 126:
        ext = _recv_exact(sock, 2)
        if not ext:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = _recv_exact(sock, 8)
        if not ext:
            return None
        length = struct.unpack("!Q", ext)[0]

    mask_key = _recv_exact(sock, 4) if masked else b""
    payload = _recv_exact(sock, length) if length > 0 else b""
    if payload is None:
        return None
    if masked and mask_key:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

    if opcode == 0x8:  # close
        return None
    if opcode == 0x9:  # ping -> pong
        try:
            sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
        except OSError:
            pass
        return ""
    if opcode == 0x1:
        return payload.decode("utf-8", errors="ignore")
    return ""


def _reader_loop() -> None:
    """Listen for UI-initiated events (e.g. Ctrl+Space activate/deactivate)."""
    while True:
        with _lock:
            sock = _sock
        if sock is None:
            threading.Event().wait(0.5)
            continue
        try:
            text = _read_server_frame(sock)
            if text is None:
                with _lock:
                    _close_sock()
                continue
            if not text:
                continue
            data = json.loads(text)
            evt = data.get("event")
            if evt == "activate":
                deactivate_event.clear()
                if _on_interrupt_cb is not None:
                    _on_interrupt_cb()
                activate_event.set()
            elif evt == "deactivate":
                activate_event.clear()
                if _on_interrupt_cb is not None:
                    _on_interrupt_cb()
                deactivate_event.set()
        except socket.timeout:
            continue
        except (OSError, json.JSONDecodeError):
            with _lock:
                _close_sock()


def _connect() -> socket.socket | None:
    """Open a localhost RFC 6455 WebSocket connection if the Electron UI is listening."""
    global _sock, _reader_started
    if _sock is not None:
        return _sock

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.35)
    try:
        s.connect((WS_HOST, WS_PORT))
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET / HTTP/1.1\r\n"
            f"Host: {WS_HOST}:{WS_PORT}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        s.sendall(req.encode("ascii"))
        resp = s.recv(1024).decode("ascii", errors="ignore")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if "101" not in resp or expected not in resp:
            s.close()
            return None
        s.settimeout(0.5)
        _sock = s
        if not _reader_started:
            _reader_started = True
            threading.Thread(target=_reader_loop, daemon=True).start()
        return _sock
    except OSError:
        s.close()
        return None


def _encode_text_frame(text: str) -> bytes:
    """Encode a masked client-to-server RFC 6455 text frame."""
    payload = text.encode("utf-8")
    length = len(payload)
    mask = os.urandom(4)

    header = bytearray([0x81])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)

    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masked


def is_available() -> bool:
    """Return True if the Electron WebSocket UI is currently reachable on localhost."""
    with _lock:
        return _connect() is not None


def _sender_loop() -> None:
    """Drain queued WebSocket frames on a single worker thread (prevents per-frame thread churn)."""
    while True:
        _is_volume_only, frame = _send_queue.get()
        with _lock:
            for _attempt in range(2):
                sock = _connect()
                if sock is None:
                    break
                try:
                    sock.sendall(frame)
                    break
                except OSError:
                    _close_sock()


def _ensure_sender() -> None:
    global _sender_started
    if not _sender_started:
        _sender_started = True
        threading.Thread(target=_sender_loop, daemon=True).start()


def emit(state: str, text: str | None = None, volume: float | None = None, keep_text: bool = False) -> bool:
    """Send a state JSON payload to the Electron popup (non-blocking, single-worker queue)."""
    payload: dict[str, object] = {"state": state}
    if text is not None:
        payload["text"] = text
    if volume is not None:
        payload["volume"] = max(0.0, min(1.0, float(volume)))
    if keep_text:
        payload["keepText"] = True

    frame = _encode_text_frame(json.dumps(payload))
    is_volume_only = bool(keep_text and text is None and volume is not None)

    with _lock:
        _ensure_sender()

    if is_volume_only:
        # Drop high-frequency mic_level updates when busy so important state changes never queue up
        try:
            _send_queue.put_nowait((True, frame))
        except queue.Full:
            pass
    else:
        try:
            _send_queue.put_nowait((False, frame))
        except queue.Full:
            # Make room by evicting one queued message if full
            try:
                _send_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                _send_queue.put_nowait((False, frame))
            except queue.Full:
                return False
    return True
