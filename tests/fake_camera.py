"""Cámara RTSP simulada (TCP, autenticación Digest) para probar sin hardware."""

import hashlib
import re
import socket
import subprocess
import sys
import threading


class FakeCamera:
    def __init__(self, host, user, password, codec="libx264", port=0):
        self.user, self.password, self.codec = user, password, codec
        self.server = socket.create_server((host, port))
        self.port = self.server.getsockname()[1]
        self.rejected = self.played = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _allowed(self, method, headers):
        auth = dict(re.findall(r'(\w+)="([^"]*)"', headers.get("authorization", "")))
        if not auth:
            return False
        md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
        want = md5(f"{md5(f'{self.user}:cam:{self.password}')}:abc123:{md5(method + ':' + auth.get('uri', ''))}")
        return auth.get("username") == self.user and auth.get("response") == want

    def _serve(self, conn):
        rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rtp.bind(("127.0.0.1", 0))
        source = None
        try:
            file = conn.makefile("rb")
            while True:
                line = file.readline()
                if not line:
                    return
                if line[:1] == b"$":  # RTCP intercalado del cliente
                    continue
                if not re.match(rb"[A-Z_]+ rtsp", line):
                    continue
                method = line.split()[0].decode()
                headers = {}
                while (row := file.readline().strip()):
                    key, _, value = row.decode().partition(":")
                    headers[key.lower()] = value.strip()
                extra, body, status = "", "", "200 OK"
                if method == "OPTIONS":
                    extra = "Public: DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
                elif not self._allowed(method, headers):
                    self.rejected += 1
                    status, extra = "401 Unauthorized", 'WWW-Authenticate: Digest realm="cam", nonce="abc123"\r\n'
                elif method == "DESCRIBE":
                    source, body = self._source(rtp.getsockname()[1])
                    extra = f"Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n"
                elif method == "SETUP":
                    extra = "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
                reply = f"RTSP/1.0 {status}\r\nCSeq: {headers.get('cseq', '0')}\r\nSession: 1\r\n{extra}\r\n{body}"
                conn.sendall(reply.encode())
                if method == "PLAY":
                    self.played += 1
                    threading.Thread(target=self._pump, args=(conn, rtp), daemon=True).start()
        except OSError:
            pass
        finally:
            conn.close()
            if source:
                source.kill()
            rtp.close()

    def _source(self, port):
        extra = ["-strict", "experimental"] if "vp9" in self.codec else ["-pix_fmt", "yuv420p", "-bf", "0"]
        process = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
             "-c:v", self.codec, "-g", "15", "-b:v", "500k", *(["-preset", "ultrafast"] if "264" in self.codec else ["-deadline", "realtime", "-cpu-used", "8"]),
             *extra, "-f", "rtp", f"rtp://127.0.0.1:{port}?pkt_size=1200"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        rows = []
        for row in process.stdout:
            rows.append(row.strip())
            if row.startswith("a=fmtp") or (row.startswith("a=rtpmap") and "vp9" in self.codec):
                break
        threading.Thread(target=process.stdout.read, daemon=True).start()
        sdp = [r for r in rows if r and not r.startswith("SDP:")] + ["a=control:track1"]
        return process, "\r\n".join(sdp) + "\r\n"

    @staticmethod
    def _pump(conn, rtp):
        try:
            while True:
                data = rtp.recv(65536)
                conn.sendall(b"$\x00" + len(data).to_bytes(2, "big") + data)
        except OSError:
            pass

    def close(self):
        self.server.close()


if __name__ == "__main__":
    camera = FakeCamera(sys.argv[1], sys.argv[3], sys.argv[4], sys.argv[5], int(sys.argv[2]))
    threading.Event().wait()
