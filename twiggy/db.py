"""SQLite persistence. All writes execute with an immediate transaction."""
import os, sqlite3, hashlib, hmac, secrets, json, time
from contextlib import contextmanager
from pathlib import Path

DB_PATH=os.environ.get("DATABASE_PATH","data/twiggy.sqlite")
SCHEMA="""
CREATE TABLE IF NOT EXISTS users(
 id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT, name TEXT NOT NULL,
 profile TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens(
 digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS carts(
 user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, items TEXT NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS confirmations(
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 version INTEGER NOT NULL, expires INTEGER NOT NULL, total INTEGER NOT NULL, extra INTEGER NOT NULL,
 consumed INTEGER NOT NULL DEFAULT 0, constraints TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders(
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), payload TEXT NOT NULL,
 created REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id,created);
CREATE TABLE IF NOT EXISTS conversations(
 user_id TEXT PRIMARY KEY REFERENCES users(id), history TEXT NOT NULL, state TEXT NOT NULL
);
"""
def init():
    Path(DB_PATH).parent.mkdir(parents=True,exist_ok=True)
    with connect() as con:
        con.executescript(SCHEMA)
def connect():
    con=sqlite3.connect(DB_PATH,timeout=15)
    con.row_factory=sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    return con
@contextmanager
def tx():
    con=connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally: con.close()

def password_hash(password, salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+":"+hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def password_ok(password, stored):
    return bool(stored and hmac.compare_digest(password_hash(password,stored.split(":")[0]),stored))
def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()
def mint(con,user_id):
    token=secrets.token_urlsafe(32)
    con.execute("INSERT INTO tokens VALUES (?,?,?)",(token_digest(token),user_id,int(time.time())+86400*7))
    return token
def create_user(profile,name="Evaluator",email=None,password=None):
    uid=secrets.token_hex(16)
    with tx() as con:
        con.execute("INSERT INTO users VALUES (?,?,?,?,?,?)",(uid,email,password_hash(password) if password else None,name,json.dumps(profile),int(time.time())))
        con.execute("INSERT INTO carts VALUES (?,?,0)",(uid,"[]"))
        return mint(con,uid)
def authenticate(token):
    if not token or len(token)>200: return None
    con=connect()
    try:
        row=con.execute("SELECT user_id FROM tokens WHERE digest=? AND expires>?",(token_digest(token),time.time())).fetchone()
        return row["user_id"] if row else None
    finally: con.close()
def login(email,password):
    with tx() as con:
        row=con.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if not row or not password_ok(password,row["password_hash"]): return None
        return mint(con,row["id"])
def user(con,uid):
    row=con.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    return {"id":uid,"name":row["name"],"email":row["email"],"profile":json.loads(row["profile"])}
def conversation(uid):
    con=connect()
    try:
        r=con.execute("SELECT * FROM conversations WHERE user_id=?",(uid,)).fetchone()
        return (json.loads(r["history"]),json.loads(r["state"])) if r else ([],{})
    finally: con.close()
def save_conversation(uid,history,state):
    with tx() as con:
        con.execute("INSERT OR REPLACE INTO conversations VALUES (?,?,?)",(uid,json.dumps(history[-30:]),json.dumps(state)))
