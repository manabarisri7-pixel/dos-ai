"""Admin tool for Dos AI accounts. Run it on the server (or in the container shell).

  python manage_users.py add alice          add a user (temporary password is shown here only)
  python manage_users.py add boss --admin     add an admin
  python manage_users.py list                 list users
  python manage_users.py disable alice      block a user (enable = allow again)
  python manage_users.py reset alice        new temporary password

Add --out-file PATH to write the temporary password to a file instead of the screen.
Data lives in DATA_DIR (default ./data).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import auth


def _deliver(name: str, pw: str, out_file: str | None) -> None:
    if out_file:
        Path(out_file).write_text(
            f"Dos AI - temporary password\nusername: {name}\npassword: {pw}\n\n"
            "ระบบจะให้เปลี่ยนรหัสผ่านตอนล็อกอินครั้งแรก เปลี่ยนแล้วให้ลบไฟล์นี้ทิ้ง\n", encoding="utf-8-sig")
        print(f"รหัสผ่านชั่วคราวของ {name} ถูกบันทึกไว้ในไฟล์ {out_file}")
    else:
        print(f"ผู้ใช้: {name}\nรหัสผ่านชั่วคราว: {pw}\n(แสดงครั้งเดียว จดแล้วบอกผู้ใช้เอง ระบบจะให้เปลี่ยนตอนล็อกอินครั้งแรก)")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="Dos AI user admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("name"); a.add_argument("--admin", action="store_true")
    a.add_argument("--out-file")
    sub.add_parser("list")
    for c in ("disable", "enable"):
        sub.add_parser(c).add_argument("name")
    r = sub.add_parser("reset"); r.add_argument("name"); r.add_argument("--out-file")
    args = p.parse_args()
    try:
        if args.cmd == "add":
            _deliver(args.name.lower(), auth.create_user(args.name, admin=args.admin), args.out_file)
        elif args.cmd == "reset":
            _deliver(args.name.lower(), auth.reset_password(args.name), args.out_file)
        elif args.cmd in ("disable", "enable"):
            auth.set_disabled(args.name, args.cmd == "disable")
            print(f"{'ปิด' if args.cmd == 'disable' else 'เปิด'}ใช้งาน {args.name.lower()} แล้ว")
        else:
            rows = auth.list_users()
            print(f"{'USER':<20}{'ROLE':<8}{'STATUS':<10}CHANGE-PW")
            for u in rows:
                print(f"{u['name']:<20}{u['role']:<8}{'disabled' if u['disabled'] else 'active':<10}"
                      f"{'pending' if u['must_change'] else '-'}")
            if not rows:
                print("(ยังไม่มีผู้ใช้)")
    except ValueError as exc:
        print(f"ผิดพลาด: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
