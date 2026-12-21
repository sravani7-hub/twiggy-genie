"""HTTP endpoints, authenticated MCP mount and streaming Genie web API."""
from contextlib import asynccontextmanager
import asyncio, json, os
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException, Request, Header
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal
from . import db, commerce as c, agent
from .mcp_server import mcp, mcp_app

@asynccontextmanager
async def lifespan(app):
    try:
        db.init()
        async with mcp.session_manager.run(): yield
    finally:
        db.shutdown()

app=FastAPI(title="Twiggy Genie Commerce API",version="1.0.0",lifespan=lifespan)

class Login(BaseModel):
    email:str=Field(min_length=3,max_length=254,pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password:str=Field(min_length=8,max_length=128)
class Signup(Login):
    name:str=Field(min_length=1,max_length=100)
    profile:c.Profile
class ChatRequest(BaseModel):
    message:str=Field(min_length=1,max_length=1500)

@app.middleware("http")
async def policies(request,call_next):
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Frame-Options"]="DENY"
    if request.url.path.startswith(("/api/","/mcp")):response.headers["Cache-Control"]="no-store"
    return response

@app.exception_handler(c.CommerceError)
async def error(request,exc): return JSONResponse({"detail":str(exc)},status_code=400)

def bearer(authorization:str|None=Header(default=None)):
    token=authorization[7:] if authorization and authorization.lower().startswith("bearer ") else ""
    uid=db.authenticate(token)
    if not uid:raise HTTPException(401,"Valid bearer token required",headers={"WWW-Authenticate":"Bearer"})
    return uid,token
def uid(auth=Depends(bearer)):return auth[0]

@app.get("/health")
def health():return {"status":"ok","catalogue":c.CATALOG.source,"restaurants":len(c.RESTAURANTS),"dishes":len(c.DISHES),"storage":db.backend()}

@app.post("/api/eval/token")
def eval_token(profile:c.Profile):
    return {"token":db.create_user(profile.model_dump())}
@app.post("/api/auth/signup")
def signup(data:Signup):
    try:token=db.create_user(data.profile.model_dump(),data.name.strip(),data.email.strip().lower(),data.password)
    except db.DuplicateEmail:raise HTTPException(409,"Email already registered")
    return {"token":token}
@app.post("/api/auth/login")
def login(data:Login):
    token=db.login(data.email.strip().lower(),data.password)
    if not token:raise HTTPException(401,"Invalid email or password")
    return {"token":token}
@app.post("/api/auth/logout")
def logout(auth=Depends(bearer)):
    with db.tx(auth[0]) as con:con.execute("DELETE FROM tokens WHERE digest=?",(db.token_digest(auth[1]),))
    return {"ok":True}
@app.get("/api/profile")
def get_profile(user_id=Depends(uid)):
    with db.tx(user_id) as con:return db.user(con,user_id)
@app.put("/api/profile")
def update_profile(profile:c.Profile,user_id=Depends(uid)):
    with db.tx(user_id) as con:
        con.execute("UPDATE users SET profile=? WHERE id=?",(profile.model_dump_json(),user_id))
        # Restriction/address changes invalidate any pending confirmation and clear old cart.
        con.execute("UPDATE carts SET items='[]',version=version+1 WHERE user_id=?",(user_id,))
        con.execute("UPDATE confirmations SET consumed=1 WHERE user_id=?",(user_id,))
        con.execute("DELETE FROM conversations WHERE user_id=?",(user_id,))
    return profile

@app.get("/api/restaurants")
def search(query:str="",cuisine:str="",min_rating:float=0,max_price:int|None=None,max_eta_minutes:int|None=None,user_id=Depends(uid)):
    return c.search(user_id,query=query,cuisine=cuisine,min_rating=min_rating,max_price=max_price,constraints=c.Constraints(max_eta=max_eta_minutes),limit=30)
@app.get("/api/restaurants/{restaurant_id}/menu")
def get_menu(restaurant_id:str,user_id=Depends(uid)):return c.menu(user_id,restaurant_id)
@app.get("/api/cart")
def get_cart(user_id=Depends(uid)):return c.view_cart(user_id)
class CartChange(BaseModel):
    dish_id:str|None=None
    quantity:int=Field(default=1,ge=0,le=100)
    action:Literal["add","set","replace","remove","clear"]="add"
    constraints:c.Constraints|None=None
@app.post("/api/cart")
def change_cart(data:CartChange,user_id=Depends(uid)):return c.change_cart(user_id,data.dish_id,data.quantity,data.action,data.constraints)
@app.post("/api/orders/preview")
def preview(user_id=Depends(uid)):return c.preview(user_id)
class Confirm(BaseModel):
    confirmation_id:str
    confirm_large_order:bool=False
@app.post("/api/orders")
def place(data:Confirm,user_id=Depends(uid)):return c.place(user_id,data.confirmation_id,data.confirm_large_order)
@app.get("/api/orders")
def orders(user_id=Depends(uid)):return c.orders(user_id)
@app.get("/api/orders/{order_id}")
def track_order(order_id:str,user_id=Depends(uid)):return c.track(user_id,order_id)
@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id:str,user_id=Depends(uid)):return c.cancel(user_id,order_id)
@app.get("/api/chat/history")
def history(user_id=Depends(uid)):
    return {"messages":db.conversation(user_id)[0]}
@app.post("/api/chat")
async def chat(data:ChatRequest,auth=Depends(bearer)):
    queue=asyncio.Queue()
    async def run():
        try: await agent.respond(auth[0],auth[1],data.message,queue.put)
        except Exception:
            await queue.put({"type":"error","message":"Genie could not reach the ordering service. Check the cart or order history before trying again."})
        finally: await queue.put(None)
    async def stream():
        task=asyncio.create_task(run())
        try:
            while True:
                event=await queue.get()
                if event is None:break
                yield json.dumps(event,ensure_ascii=False)+"\n"
        finally:
            if not task.done():task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    return StreamingResponse(stream(),media_type="application/x-ndjson",headers={"X-Accel-Buffering":"no"})
@app.get("/api/events/orders")
async def order_events(request:Request,user_id=Depends(uid)):
    async def stream():
        previous=""
        while not await request.is_disconnected():
            snapshot=json.dumps([o.model_dump() for o in c.orders(user_id)])
            if snapshot!=previous:yield "data: "+snapshot+"\n\n";previous=snapshot
            else:yield ": heartbeat\n\n"
            await asyncio.sleep(3)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"X-Accel-Buffering":"no"})
# Keep exact /mcp endpoint (avoid /mcp/ redirect).
app.mount("/static",StaticFiles(directory="static"),name="static")
@app.get("/",include_in_schema=False)
def root():return FileResponse("static/index.html")
app.mount("/",mcp_app,name="mcp")
