#!/usr/bin/env python3
"""Fluffycorn Relay-Server: verbindet zwei Spieler über einen Raum-Code.

Nur Python-Standardbibliothek, keine Installation nötig.
Start:  python3 relay_server.py [Port]     (Standard-Port 8765)
Auf Render kommt der Port aus der Umgebungsvariable PORT.

Ablauf: Spieler 1 sendet {"type":"create"} und bekommt einen Raum-Code
(z. B. AB12). Spieler 2 sendet {"type":"join","code":"AB12"}. Danach
leitet der Server alle {"type":"msg","data":...} Nachrichten an den
jeweils anderen Spieler im Raum weiter. Mehr macht er nicht – das Spiel
selbst läuft auf den Geräten der Spieler.
"""
import base64
import hashlib
import json
import os
import random
import socket
import struct
import sys
import threading

PORT = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8765))
# Gut lesbare Zeichen: keine 0/O, 1/I/L Verwechslungen
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
rooms = {}          # code -> [conn_host, conn_guest oder None]
rooms_lock = threading.Lock()


def make_code():
    while True:
        code = "".join(random.choice(CODE_CHARS) for _ in range(4))
        if code not in rooms:
            return code


class WSConn:
    """Minimale WebSocket-Verbindung (Text-Nachrichten, Ping/Pong)."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.send_lock = threading.Lock()
        self.alive = True

    def _read_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("geschlossen")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def handshake(self):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("geschlossen")
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        self.buf = rest
        key = ""
        for line in head.decode("utf-8", "ignore").split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        if not key:
            # Normale HTTP-Anfrage (z. B. Render-Healthcheck): freundlich
            # mit 200 antworten statt Verbindung abzubrechen.
            body = b"Fluffycorn Relay laeuft.\n"
            self.sock.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"Connection: close\r\n\r\n" + body
            )
            raise ConnectionError("HTTP-Healthcheck beantwortet")
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        self.sock.sendall(
            ("HTTP/1.1 101 Switching Protocols\r\n"
             "Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode()
        )

    def recv_text(self):
        """Liest eine komplette Text-Nachricht (None bei Close)."""
        payload = b""
        while True:
            b0, b1 = self._read_exact(2)
            fin = b0 & 0x80
            opcode = b0 & 0x0F
            masked = b1 & 0x80
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length) if length else b""
            if masked:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            if opcode == 0x8:      # Close
                return None
            if opcode == 0x9:      # Ping -> Pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:      # Pong
                continue
            payload += data
            if fin:
                return payload.decode("utf-8", "ignore")

    def _send_frame(self, opcode, data):
        header = bytes([0x80 | opcode])
        if len(data) < 126:
            header += bytes([len(data)])
        elif len(data) < 65536:
            header += bytes([126]) + struct.pack(">H", len(data))
        else:
            header += bytes([127]) + struct.pack(">Q", len(data))
        with self.send_lock:
            self.sock.sendall(header + data)

    def send_json(self, obj):
        try:
            self._send_frame(0x1, json.dumps(obj).encode())
            return True
        except OSError:
            self.alive = False
            return False

    def close(self):
        self.alive = False
        try:
            self.sock.close()
        except OSError:
            pass


def handle_client(sock, addr):
    conn = WSConn(sock)
    my_code = None
    try:
        conn.handshake()
        print(f"[RELAY] Verbindung von {addr[0]}", flush=True)
        while True:
            text = conn.recv_text()
            if text is None:
                break
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "create" and my_code is None:
                with rooms_lock:
                    my_code = make_code()
                    rooms[my_code] = [conn, None]
                print(f"[RELAY] Raum {my_code} erstellt", flush=True)
                conn.send_json({"type": "created", "code": my_code})
            elif kind == "join" and my_code is None:
                code = str(msg.get("code", "")).strip().upper()
                with rooms_lock:
                    room = rooms.get(code)
                    if room is None:
                        error = "Raum nicht gefunden. Code prüfen!"
                    elif room[1] is not None:
                        error = "Raum ist schon voll."
                    else:
                        error = None
                        room[1] = conn
                        my_code = code
                if error:
                    print(f"[RELAY] Beitritt abgelehnt ({code}): {error}", flush=True)
                    conn.send_json({"type": "error", "message": error})
                else:
                    print(f"[RELAY] Raum {code}: Freund beigetreten", flush=True)
                    conn.send_json({"type": "joined", "code": code})
                    room[0].send_json({"type": "peer_joined", "code": code})
            elif kind == "msg" and my_code is not None:
                with rooms_lock:
                    room = rooms.get(my_code)
                if room:
                    other = room[1] if room[0] is conn else room[0]
                    if other is not None:
                        other.send_json({"type": "msg", "data": msg.get("data")})
    except (ConnectionError, OSError):
        pass
    finally:
        if my_code is not None:
            with rooms_lock:
                room = rooms.pop(my_code, None)
            if room:
                other = room[1] if room[0] is conn else room[0]
                if other is not None and other.alive:
                    other.send_json({"type": "peer_left"})
                print(f"[RELAY] Raum {my_code} geschlossen", flush=True)
        conn.close()


def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", PORT))
    server.listen(64)
    print(f"[RELAY] Fluffycorn Relay läuft auf Port {PORT} (ws://127.0.0.1:{PORT})", flush=True)
    while True:
        sock, addr = server.accept()
        threading.Thread(target=handle_client, args=(sock, addr), daemon=True).start()


if __name__ == "__main__":
    main()
