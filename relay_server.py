#!/usr/bin/env python3
"""Fluffycorn Relay-Server: verbindet bis zu 4 Spieler über einen Raum-Code.

Nur Python-Standardbibliothek, keine Installation nötig.
Start:  python3 relay_server.py [Port]     (Standard-Port 8765)
Auf Render kommt der Port aus der Umgebungsvariable PORT.

Ablauf: Spieler 1 (Host) sendet {"type":"create","skin":0} und bekommt
einen Raum-Code (z. B. AB12) plus seine Spieler-ID. Bis zu 3 weitere
Spieler senden {"type":"join","code":"AB12","skin":1}; ein 5. Spieler
wird mit «Raum voll» abgelehnt. Bei jeder Änderung bekommen alle eine
Lobby-Liste {"type":"lobby","players":[{"id":1,"skin":0,"host":true},...],
"host_id":1}. Skin-Wechsel in der Lobby: {"type":"update","skin":2}.
Spiel-Nachrichten {"type":"msg","data":...} gehen an alle anderen im Raum,
mit "from": <Spieler-ID des Absenders>. Wer geht, löst bei den anderen
{"type":"peer_left","player_id":...} aus; geht der Host, wird der Spieler
mit der kleinsten ID neuer Host. Rennen starten/Revanche macht der Host
selbst über eine msg-Nachricht – der Relay leitet nur weiter. Das Spiel
läuft auf den Geräten der Spieler. Abwärtskompatibel: alte 2-Spieler-
Clients bekommen weiterhin created/joined/peer_joined/peer_left/error.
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
MAX_PLAYERS = 4
rooms = {}          # code -> {"players": {id: conn}, "info": {id: {"skin":..}}, "host_id": id}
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



def _clean_skin(value):
    return value if isinstance(value, (int, str)) else 0


def _players_payload(room):
    return [
        {"id": pid, "skin": room["info"].get(pid, {}).get("skin", 0),
         "host": pid == room["host_id"]}
        for pid in sorted(room["players"])
    ]


def _broadcast(room, obj, exclude_id=None):
    for pid, conn in list(room["players"].items()):
        if pid != exclude_id:
            conn.send_json(obj)


def _lobby_obj(code, room):
    return {"type": "lobby", "code": code, "host_id": room["host_id"],
            "players": _players_payload(room)}


def handle_client(sock, addr):
    conn = WSConn(sock)
    my_code = None
    my_id = None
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
                    my_id = 1
                    rooms[my_code] = {
                        "players": {1: conn},
                        "info": {1: {"skin": _clean_skin(msg.get("skin", 0))}},
                        "host_id": 1,
                    }
                    room = rooms[my_code]
                print(f"[RELAY] Raum {my_code} erstellt (Spieler 1 = Host)", flush=True)
                conn.send_json({"type": "created", "code": my_code,
                                "player_id": my_id, "host_id": 1,
                                "players": _players_payload(room)})
            elif kind == "join" and my_code is None:
                code = str(msg.get("code", "")).strip().upper()
                with rooms_lock:
                    room = rooms.get(code)
                    if room is None:
                        error = "Raum nicht gefunden. Code prüfen!"
                    elif len(room["players"]) >= MAX_PLAYERS:
                        error = "Raum voll (max. 4 Spieler)."
                    else:
                        error = None
                        my_id = next(i for i in range(1, MAX_PLAYERS + 1)
                                     if i not in room["players"])
                        room["players"][my_id] = conn
                        room["info"][my_id] = {"skin": _clean_skin(msg.get("skin", 0))}
                        my_code = code
                if error:
                    print(f"[RELAY] Beitritt abgelehnt ({code}): {error}", flush=True)
                    conn.send_json({"type": "error", "message": error})
                else:
                    print(f"[RELAY] Raum {code}: Spieler {my_id} beigetreten "
                          f"({len(room['players'])}/{MAX_PLAYERS})", flush=True)
                    conn.send_json({"type": "joined", "code": code,
                                    "player_id": my_id, "host_id": room["host_id"],
                                    "players": _players_payload(room)})
                    _broadcast(room, {"type": "peer_joined", "code": code,
                                      "player_id": my_id, "host_id": room["host_id"],
                                      "players": _players_payload(room)},
                               exclude_id=my_id)
                    _broadcast(room, _lobby_obj(code, room))
            elif kind == "update" and my_code is not None:
                with rooms_lock:
                    room = rooms.get(my_code)
                    if room and my_id in room["info"]:
                        room["info"][my_id]["skin"] = _clean_skin(msg.get("skin", 0))
                if room:
                    _broadcast(room, _lobby_obj(my_code, room))
            elif kind == "msg" and my_code is not None:
                with rooms_lock:
                    room = rooms.get(my_code)
                    data = msg.get("data")
                    if room and isinstance(data, dict) and "skin" in data \
                            and my_id in room["info"]:
                        room["info"][my_id]["skin"] = _clean_skin(data.get("skin"))
                if room:
                    _broadcast(room, {"type": "msg", "from": my_id, "data": data},
                               exclude_id=my_id)
    except (ConnectionError, OSError):
        pass
    finally:
        if my_code is not None and my_id is not None:
            with rooms_lock:
                room = rooms.get(my_code)
                if room is not None:
                    room["players"].pop(my_id, None)
                    room["info"].pop(my_id, None)
                    if not room["players"]:
                        rooms.pop(my_code, None)
                        room = None
                    elif room["host_id"] == my_id:
                        room["host_id"] = min(room["players"])
            if room is not None:
                print(f"[RELAY] Raum {my_code}: Spieler {my_id} gegangen, "
                      f"{len(room['players'])} übrig, Host ist Spieler {room['host_id']}",
                      flush=True)
                _broadcast(room, {"type": "peer_left", "code": my_code,
                                  "player_id": my_id, "host_id": room["host_id"],
                                  "players": _players_payload(room)})
                _broadcast(room, _lobby_obj(my_code, room))
            else:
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
