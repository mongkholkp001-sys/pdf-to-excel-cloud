"""
run_online_server.py - ตัวขับเคลื่อนเซิร์ฟเวอร์ระดับ Production (Multi-threaded WSGI)
- ใช้พอร์ตเฉพาะ 5055 เพื่อไม่ให้ชนกับโปรแกรมอื่น (เช่น port 5000, 8000, 8080)
- ตรวจสอบอัตโนมัติว่าเซิร์ฟเวอร์เปิดอยู่แล้วหรือไม่ (ป้องกันการรันซ้ำซ้อน/รันทับกัน)
- หากพอร์ต 5055 ถูกโปรแกรมอื่นใช้งานอยู่ จะสลับไปพอร์ตว่างถัดไปอัตโนมัติ (5056, 5057, ...)
- เปิดหน้าเว็บเบราว์เซอร์ให้อัตโนมัติเมื่อกดรัน
"""

import os
import sys
import time
import socket
import subprocess
import threading
import webbrowser
import urllib.request

try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from waitress import serve
import app as flask_app
import database

DEFAULT_PORT = 5055


def get_local_ip():
    """ดึง IP Address วงแลนของเครื่องนี้"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


def is_port_in_use(port):
    """ตรวจสอบว่าพอร์ตมีการใช้งานอยู่หรือไม่"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.8)
        return s.connect_ex(('127.0.0.1', port)) == 0


def is_our_server_running(port):
    """ตรวจสอบว่าพอร์ตที่เปิดอยู่คือโปรแกรม PDF to Excel ของเราเองหรือไม่"""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/login", headers={'User-Agent': 'LocalLauncherCheck'})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            html = resp.read().decode('utf-8', errors='ignore')
            return ('PDF to Excel' in html) or ('ท.ร.14/1' in html) or ('เข้าสู่ระบบ' in html)
    except Exception:
        return False


def find_available_port(start_port=DEFAULT_PORT):
    """หาพอร์ตว่างกรณีพอร์ตหลักถูกโปรแกรมอื่นใช้งาน"""
    for p in range(start_port, start_port + 20):
        if not is_port_in_use(p):
            return p
    return start_port


def kill_port_process(port):
    """ปิดโปรเซสที่ถือครองพอร์ตเฉพาะที่ระบุ (สำหรับโหมดรีสตาร์ท)"""
    try:
        out = subprocess.check_output(['netstat', '-aon'], text=True, errors='ignore')
        pids = set()
        for line in out.splitlines():
            if f":{port} " in line and "LISTENING" in line:
                parts = line.split()
                if parts:
                    pid = parts[-1]
                    if pid.isdigit() and int(pid) > 0:
                        pids.add(pid)
        for pid in pids:
            print(f"[*] กำลังปิดเซิร์ฟเวอร์เดิมบนพอร์ต {port} (PID: {pid}) เพื่อเริ่มใหม่...")
            subprocess.run(['taskkill', '/F', '/PID', pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if pids:
            time.sleep(1.0)
    except Exception:
        pass


def open_browser_delayed(url, delay=1.2):
    def _open():
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass
    t = threading.Thread(target=_open, daemon=True)
    t.start()


def main():
    database.init_db()

    auto_open = ('--open-browser' in sys.argv) or (os.environ.get('AUTO_OPEN_BROWSER', '0') == '1')
    force_restart = ('--restart' in sys.argv)
    requested_port = int(os.environ.get('PORT', DEFAULT_PORT))

    if force_restart:
        kill_port_process(requested_port)

    # 1. ตรวจสอบว่าโปรแกรมของเรารันค้างอยู่แล้วหรือไม่
    if is_port_in_use(requested_port):
        if is_our_server_running(requested_port):
            url = f"http://127.0.0.1:{requested_port}"
            print("=" * 68)
            print(" [OK] ระบบแปลงไฟล์ PDF เป็น Excel (พอร์ต 5055) เปิดทำงานอยู่แล้ว!")
            print(f" [OK] ไม่ต้องรันซ้ำ ระบบกำลังเปิดหน้าเว็บเบราว์เซอร์ไปที่: {url}")
            print("=" * 68)
            try:
                webbrowser.open(url)
            except Exception:
                pass
            time.sleep(2.0)
            return
        else:
            # พอร์ต 5055 ถูกโปรแกรมอื่นแย่งใช้ -> ขยับไปพอร์ตว่างอัตโนมัติ
            new_port = find_available_port(requested_port + 1)
            print(f"[!] พอร์ต {requested_port} ถูกโปรแกรมอื่นใช้งานอยู่ ระบบสลับไปใช้พอร์ต {new_port} อัตโนมัติ")
            port = new_port
    else:
        port = requested_port

    local_ip = get_local_ip()
    url = f"http://127.0.0.1:{port}"

    print("=" * 68)
    print("   ระบบแปลงไฟล์ PDF เป็น Excel (ท.ร.14/1 & ข้อมูลที่ดิน 25 คอลัมน์)")
    print("=" * 68)
    print(f"[*] สถานะเซิร์ฟเวอร์:  กำลังทำงาน (Waitress Multi-threaded Server)")
    print(f"[*] พอร์ตเฉพาะ (Port): {port} (แยกพอร์ตอิสระ ไม่ชนกับโปรแกรมอื่น)")
    print(f"[*] ฐานข้อมูล:        SQLite (WAL Mode)")
    print("-" * 68)
    print(f"[*] ช่องทางการเข้าใช้งาน:")
    print(f"    1. บนเครื่องนี้ (Localhost):    {url}")
    print(f"    2. ในวงแลน / Wi-Fi เดียวกัน:    http://{local_ip}:{port}")
    print("=" * 68)
    print(" (ย่อหน้าต่างนี้ลงได้ตามปกติ — กดปุ่มกากบาทปิดหน้าต่างนี้เมื่อเลิกใช้งาน)\n")

    if auto_open:
        open_browser_delayed(url, delay=1.2)

    serve(
        flask_app.app,
        host='0.0.0.0',
        port=port,
        threads=16,
        max_request_body_size=2 * 1024 * 1024 * 1024,
    )


if __name__ == '__main__':
    main()
