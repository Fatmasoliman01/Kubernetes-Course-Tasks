import os, time
import mysql.connector
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from contextlib import asynccontextmanager

APP_TITLE        = os.getenv("APP_TITLE",        "MLOPS MENA Guestbook")
MYSQL_WRITE_HOST = os.getenv("MYSQL_WRITE_HOST", "mysql-write-svc")
MYSQL_READ_HOST  = os.getenv("MYSQL_READ_HOST",  "mysql-read-svc")
MYSQL_PORT       = int(os.getenv("MYSQL_PORT",   "3306"))
MYSQL_USER       = os.getenv("MYSQL_USER",       "guestbook")
DB_PASSWORD      = os.getenv("DB_PASSWORD",      "")
MYSQL_DATABASE   = os.getenv("MYSQL_DATABASE",   "guestbook")

def get_write_connection():
    return mysql.connector.connect(
        host=MYSQL_WRITE_HOST, port=MYSQL_PORT,
        user=MYSQL_USER, password=DB_PASSWORD,
        database=MYSQL_DATABASE)

def get_read_connection():
    return mysql.connector.connect(
        host=MYSQL_READ_HOST, port=MYSQL_PORT,
        user=MYSQL_USER, password=DB_PASSWORD,
        database=MYSQL_DATABASE)

def wait_for_db(retries=30, delay=3):
    for i in range(retries):
        try:
            conn = get_write_connection(); conn.close()
            print(f"[startup] DB ready"); return
        except Exception as e:
            print(f"[startup] waiting ({i+1}/{retries}): {e}")
            time.sleep(delay)
    raise RuntimeError("DB not reachable")

def init_db():
    conn = get_write_connection(); cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(255) NOT NULL,
        message TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
    conn.commit(); cur.close(); conn.close()

@asynccontextmanager
async def lifespan(app: FastAPI):
    wait_for_db(); init_db(); yield

app = FastAPI(title=APP_TITLE, lifespan=lifespan)

class MessageIn(BaseModel):
    name: str
    message: str

@app.get("/api/info")
def info():
    return {"title": APP_TITLE, "status": "ok", "version": "task3"}

@app.get("/api/messages")
def get_messages():
    try:
        conn = get_read_connection(); cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id, name, message, created_at FROM messages ORDER BY created_at DESC")
        rows = cur.fetchall(); cur.close(); conn.close()
        for r in rows: r["created_at"] = str(r["created_at"])
        return rows
    except Exception as e: raise HTTPException(500, str(e))

@app.post("/api/messages", status_code=201)
def post_message(msg: MessageIn):
    try:
        conn = get_write_connection(); cur = conn.cursor()
        cur.execute("INSERT INTO messages (name, message) VALUES (%s, %s)", (msg.name, msg.message))
        conn.commit(); cur.close(); conn.close()
        return {"status": "created"}
    except Exception as e: raise HTTPException(500, str(e))
