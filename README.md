# Fluffycorn Relay-Server

Kleiner Server, der zwei Spieler über einen Raum-Code verbindet.
Nur Python-Standardbibliothek – nichts installieren, keine Accounts.

## Lokal starten (Test)

```bash
python3 relay_server.py          # Port 8765
python3 relay_server.py 9000     # anderer Port
```

Dann im Spiel: **H** = Raum erstellen, Code ablesen. Freund: **J**,
Code eintippen, Enter. Das Spiel verbindet sich standardmässig mit
`ws://127.0.0.1:8765` (Konstante `RELAY_URL` oben in `main.gd`).

## Gratis auf Render hosten (für Freunde über Internet)

Vorbereitet und lokal getestet. Noch NICHT deployt – die Schritte:

1. Dieses `server/`-Verzeichnis als GitHub-Repo hochladen
   (`relay_server.py`, `render.yaml`, `requirements.txt`, `README.md`
   im Repo-Root).
2. Auf render.com mit GitHub anmelden (keine Kreditkarte für Free).
3. «New +» → «Blueprint» (oder «Web Service») → Repo wählen.
   Render liest `render.yaml`: Python, **Free-Plan**, Startbefehl
   `python3 relay_server.py`, Healthcheck auf `/`.
4. Deploy abwarten. Die Adresse ist dann z. B.
   `https://fluffycorn-relay.onrender.com`.
5. Im Spiel in `main.gd` die Konstante ändern:
   `const RELAY_URL := "wss://fluffycorn-relay.onrender.com"`
   (wss statt ws, weil Render verschlüsselt; kein Port nötig).

Gut zu wissen: Der Gratis-Dienst schläft nach ca. 15 Minuten ohne
Spieler ein und braucht beim ersten Verbinden ca. 1 Minute zum
Aufwachen. Danach läuft alles normal. Kosten: CHF 0.

Der Port kommt auf Render aus der Umgebungsvariable `PORT`
(fällt lokal auf Argument/8765 zurück). Normale HTTP-Anfragen ohne
WebSocket bekommen «200 Fluffycorn Relay laeuft.» als Healthcheck.

Hinweis: Auf der Nintendo Switch wäre später Nintendo Switch Online
der eigene Weg für Online-Spiele; dieser Relay ist für PC/Handy-Version.
