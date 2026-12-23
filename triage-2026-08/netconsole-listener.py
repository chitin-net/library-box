#!/usr/bin/env python3
"""Netconsole sink for the Library Box storage triage.

The Pi cannot log a storage failure to the storage that failed — three times
now the kernel's error messages died with the disk they described. Netconsole
sends printk output over UDP as it happens, so this listener captures the
NVMe/EXT4 errors at the moment of failure, on a different machine.

    ./netconsole-listener.py            # listen on 0.0.0.0:6666, append to netconsole.log

Every datagram is stamped with local receive time, because the Pi's own
timestamps stop being trustworthy the instant its clock source or disk goes.
"""
import datetime
import socket
import sys
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 6666
LOG = Path(__file__).resolve().parent / "netconsole.log"

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(("0.0.0.0", PORT))

banner = f"===== netconsole listener started {datetime.datetime.now().isoformat()} on udp/{PORT} ====="
print(banner, flush=True)
with LOG.open("a", encoding="utf-8") as fh:
    fh.write(banner + "\n")
    fh.flush()
    while True:
        try:
            data, addr = sock.recvfrom(65535)
        except KeyboardInterrupt:
            break
        except OSError as e:
            fh.write(f"[listener error] {e}\n")
            fh.flush()
            continue
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        text = data.decode("utf-8", errors="replace").rstrip("\n")
        for line in text.splitlines() or [""]:
            out = f"{ts} {addr[0]} | {line}"
            print(out, flush=True)
            fh.write(out + "\n")
        fh.flush()          # flush every datagram: the next one may never arrive
