"""Single authoritative business layer shared by MCP and REST. No LLM trust."""
from __future__ import annotations
import json, secrets, time, os, re
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, field_validator
from . import db
from .catalog import load, CITIES, city_key, allergens, travel_minutes, Dish, Restaurant

CATALOG=load()
RESTAURANTS={r.id:r for r in CATALOG.restaurants}
DISHES={d.id:d for d in CATALOG.dishes}
MENUS={r:[] for r in RESTAURANTS}
for d in CATALOG.dishes: MENUS[d.restaurant_id].append(d)
CITY_COORDS={city_key(k):v for k,v in CITIES.items()}
Diet=Literal["veg","jain","eggetarian","nonveg"]
class Profile(BaseModel):
    diet: Diet="veg"
    allergens: list[str]=Field(default_factory=list,max_length=30)
    city: str=Field(min_length=2,max_length=80)
    budget: int=Field(default=500,ge=1,le=100000)
    address: str=Field(default="City centre (demo delivery)",max_length=500)
    latitude: float|None=Field(default=None,ge=-90,le=90)
    longitude: float|None=Field(default=None,ge=-180,le=180)
    @field_validator("city")
    @classmethod
    def valid_city(cls,v):
        if city_key(v) not in {city_key(r.city) for r in RESTAURANTS.values()}:
            raise ValueError("City is outside the delivery area")
        return next(r.city for r in RESTAURANTS.values() if city_key(r.city)==city_key(v))

class Constraints(BaseModel):
    diet: Diet|None=None
    exclude_allergens: list[str]=Field(default_factory=list,max_length=30)
    max_total: int|None=Field(default=None,ge=1,le=100000)
    max_eta: int|None=Field(default=None,ge=1,le=240)
    spice_level: int|None=Field(default=None,ge=0,le=5)
    max_spice: int|None=Field(default=None,ge=0,le=5)
    allow_budget_override: bool=False

class MenuItem(BaseModel):
    dish_id: str
    id: str
    restaurant_id: str
    name: str
    cuisine: str
    veg_type: str
    diet: str
    jain_friendly: bool
    allergens: list[str]|None
    price: int
    spice_level: int
    prep_minutes: int
    eta_minutes: int
    rating: float

class SearchHit(BaseModel):
    restaurant_id: str
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    min_price: int
    eta_minutes: int
    matches: list[MenuItem]

class SearchResult(BaseModel):
    restaurants: list[SearchHit]
    total: int
class MenuResult(BaseModel):
    restaurant_id: str
    restaurant_name: str
    is_open: bool
    dishes: list[MenuItem]
class CartLine(MenuItem):
    quantity: int
    subtotal: int
class Cart(BaseModel):
    items: list[CartLine]
    total: int
    currency: str="INR"
    eta_minutes: int=0
    version: int
    default_budget: int
    constraints: Constraints
class Preview(BaseModel):
    confirmation_id: str
    expires_at: int
    cart: Cart
    address: str
    requires_extra_confirmation: bool
    message: str
class Order(BaseModel):
    order_id: str
    status: str
    cart: Cart
    address: str
    created_at: float
    timeline: list[str]
class Placement(BaseModel):
    order: Order|None=None
    requires_extra_confirmation: bool=False
    message: str
class CommerceError(Exception): pass

def eligible(d: Dish,p: dict,c: Constraints) -> bool:
    for diet in (p["diet"], c.diet):
        if diet=="jain" and not (d.jain and d.diet in ("veg","jain")): return False
        if diet=="veg" and d.diet not in ("veg","jain"): return False
        if diet=="eggetarian" and d.diet=="nonveg": return False
    # Missing allergen metadata is not treated as safe.
    if d.allergens is None: return False
    banned=allergens(p.get("allergens",[])+c.exclude_allergens)
    if banned & allergens(d.allergens): return False
    # Conservative name check for obvious catalogue mismatches
    if "peanut" in banned and re.search(r"\b(peanut|groundnut)\b",d.name,re.I): return False
    if "shellfish" in banned and re.search(r"\b(prawn|shrimp|crab|lobster)\b",d.name,re.I): return False
    if "egg" in banned and (d.diet=="eggetarian" or re.search(r"\begg\b",d.name,re.I)): return False
    if c.spice_level is not None and d.spice_level<c.spice_level: return False
    if c.max_spice is not None and d.spice_level>c.max_spice: return False
    return d.available

def eta(d,p):
    r=RESTAURANTS[d.restaurant_id]
    base=CITY_COORDS.get(city_key(p["city"]),(r.latitude,r.longitude))
    lat=p.get("latitude");lon=p.get("longitude")
    return d.prep_minutes+travel_minutes(base[0] if lat is None else lat,base[1] if lon is None else lon,r)
def item(d,p):
    return MenuItem(id=d.id,dish_id=d.id,restaurant_id=d.restaurant_id,name=d.name,cuisine=d.cuisine,
        veg_type="egg" if d.diet=="eggetarian" else d.diet,diet=d.diet,jain_friendly=d.jain,
        allergens=d.allergens,price=d.price,spice_level=d.spice_level,prep_minutes=d.prep_minutes,
        eta_minutes=eta(d,p),rating=d.rating)
def profile(uid):
    with db.tx(uid) as con: return db.user(con,uid)["profile"]
def words_match(name,query):
    return all(w in name.casefold() for w in re.findall(r"[\w]+",query.casefold()))
def search(uid,*,query="",cuisine="",restaurant_name="",city="",min_rating=0,max_price=None,quantity=1,
           constraints=None,limit=10,include_closed=False):
    p=profile(uid); c=constraints or Constraints()
    if city and city_key(city)!=city_key(p["city"]): raise CommerceError("Search city must match your delivery profile")
    budget=c.max_total if c.max_total is not None else (100000 if c.allow_budget_override else p["budget"])
    hits=[]
    for r in RESTAURANTS.values():
        if city_key(r.city)!=city_key(p["city"]) or (not r.is_open and not include_closed) or r.rating<min_rating: continue
        if cuisine and cuisine.casefold() not in r.cuisine.casefold(): continue
        if restaurant_name and not words_match(r.name,restaurant_name): continue
        matches=[]
        for d in MENUS[r.id]:
            if query and not words_match(d.name,query): continue
            if not eligible(d,p,c): continue
            if d.price*quantity>budget or (max_price is not None and d.price>max_price): continue
            if c.max_eta and eta(d,p)>c.max_eta: continue
            matches.append(item(d,p))
        if not matches: continue
        matches.sort(key=lambda d:(d.price if c.allow_budget_override else -d.rating,d.eta_minutes,d.price))
        hits.append(SearchHit(restaurant_id=r.id,id=r.id,name=r.name,city=r.city,cuisine=r.cuisine,rating=r.rating,
            is_open=r.is_open,min_price=min(d.price for d in matches),eta_minutes=min(d.eta_minutes for d in matches),matches=matches[:12]))
    hits.sort(key=lambda r:(min(d.price for d in r.matches) if c.allow_budget_override else -max(d.rating for d in r.matches),r.eta_minutes,-r.rating))
    return SearchResult(restaurants=hits[:limit],total=len(hits))

def menu(uid,restaurant_id,query="",constraints=None):
    p=profile(uid); c=constraints or Constraints()
    r=RESTAURANTS.get(restaurant_id)
    if not r or city_key(r.city)!=city_key(p["city"]): raise CommerceError("Restaurant not found in your city")
    items=[item(d,p) for d in MENUS[r.id] if eligible(d,p,c) and (not query or words_match(d.name,query)) and (not c.max_eta or eta(d,p)<=c.max_eta)]
    return MenuResult(restaurant_id=r.id,restaurant_name=r.name,is_open=r.is_open,dishes=items)

def read_cart(con,uid):
    r=con.execute("SELECT * FROM carts WHERE user_id=?",(uid,)).fetchone()
    payload=json.loads(r["items"])
    if isinstance(payload,list): return payload,r["version"],Constraints()
    return payload["items"],r["version"],Constraints.model_validate(payload.get("constraints",{}))

def cart_build(p,lines,version,c):
    items=[]
    for line in lines:
        d=DISHES[line["dish_id"]]
        items.append(CartLine(**item(d,p).model_dump(),quantity=line["quantity"],subtotal=d.price*line["quantity"]))
    return Cart(items=items,total=sum(i.subtotal for i in items),eta_minutes=max((i.eta_minutes for i in items),default=0),
        version=version,default_budget=p["budget"],constraints=c)
def validate_cart(cart,p,c):
    for i in cart.items:
        d=DISHES[i.dish_id];r=RESTAURANTS[d.restaurant_id]
        if not r.is_open: raise CommerceError("Restaurant is closed")
        if city_key(r.city)!=city_key(p["city"]): raise CommerceError("Dish belongs to another city")
        if not eligible(d,p,c): raise CommerceError("Dish violates your diet, allergen or spice restrictions")
        if c.max_eta and i.eta_minutes>c.max_eta: raise CommerceError("Delivery ETA exceeds request")
    if c.max_total is not None and cart.total>c.max_total: raise CommerceError("Cart exceeds requested budget")
    if cart.total>p["budget"] and not c.allow_budget_override: raise CommerceError("Cart exceeds default budget; ask the user to approve a larger budget first")
    if len({i.restaurant_id for i in cart.items})>1: raise CommerceError("One restaurant per cart; replace the cart to switch restaurants")

def merge_constraints(old, new):
    if new is None:return old
    v=old.model_dump(); n=new.model_dump(exclude_unset=True)
    # Existing conversational allergy restrictions cannot be cleared mid-cart.
    n["exclude_allergens"]=list(set(old.exclude_allergens+new.exclude_allergens))
    if old.diet and new.diet and old.diet!=new.diet:
        if "jain" in (old.diet,new.diet): n["diet"]="jain"
        elif "veg" in (old.diet,new.diet): n["diet"]="veg"
        elif "eggetarian" in (old.diet,new.diet): n["diet"]="eggetarian"
    if old.max_total and new.max_total: n["max_total"]=min(old.max_total,new.max_total)
    if old.max_eta and new.max_eta: n["max_eta"]=min(old.max_eta,new.max_eta)
    v.update({k:val for k,val in n.items() if val is not None});return Constraints(**v)

def change_cart(uid,dish_id=None,quantity=1,action="add",constraints=None):
    with db.tx(uid) as con:
        p=db.user(con,uid)["profile"];lines,version,old=read_cart(con,uid)
        if action=="clear": lines=[];c=Constraints()
        else:
            c=merge_constraints(old,constraints)
            if dish_id not in DISHES: raise CommerceError("Unknown dish ID")
            if action=="replace":
                lines=[]
                if constraints and constraints.max_spice is not None: c=c.model_copy(update={"spice_level":None})
                if constraints and constraints.spice_level is not None: c=c.model_copy(update={"max_spice":None})
                # Replace can retain restrictions but explicit overrides remain scoped to the request
            index=next((i for i,l in enumerate(lines) if l["dish_id"]==dish_id),None)
            if action=="remove" or quantity==0:
                if index is not None: lines.pop(index)
            elif index is not None:
                lines[index]["quantity"]=quantity if action=="set" else lines[index]["quantity"]+quantity
            else: lines.append({"dish_id":dish_id,"quantity":quantity})
            if any(not 1<=l["quantity"]<=100 for l in lines):raise CommerceError("Quantity must be between 1 and 100")
        cart=cart_build(p,lines,version+1,c)
        validate_cart(cart,p,c)
        con.execute("UPDATE carts SET items=?,version=? WHERE user_id=?",(json.dumps({"items":lines,"constraints":c.model_dump()}),cart.version,uid))
        con.execute("UPDATE confirmations SET consumed=1 WHERE user_id=?",(uid,))
        return cart
def view_cart(uid):
    with db.tx(uid) as con:
        p=db.user(con,uid)["profile"];lines,version,c=read_cart(con,uid)
        return cart_build(p,lines,version,c)
def preview(uid):
    with db.tx(uid) as con:
        p=db.user(con,uid)["profile"];lines,version,c=read_cart(con,uid);cart=cart_build(p,lines,version,c)
        if not cart.items: raise CommerceError("Cart is empty")
        validate_cart(cart,p,c)
        extra=cart.total>2000 or cart.total>p["budget"]
        cid=secrets.token_urlsafe(24);expires=int(time.time())+300
        con.execute("UPDATE confirmations SET consumed=1 WHERE user_id=?",(uid,))
        con.execute("INSERT INTO confirmations(id,user_id,version,expires,total,extra,constraints) VALUES (?,?,?,?,?,?,?)",
            (cid,uid,version,expires,cart.total,int(extra),c.model_dump_json()))
        return Preview(confirmation_id=cid,expires_at=expires,cart=cart,address=p["address"],requires_extra_confirmation=extra,
            message="Review the cart and ask for explicit confirmation. Large/default-budget-exceeding orders require two confirmations." if extra else "Review this cart and wait for explicit confirmation.")

STEPS=["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
def order_model(row):
    payload=json.loads(row["payload"]); step=max(1,int(os.environ.get("ORDER_STEP_SECONDS","25")))
    idx=min(4,int(max(0,time.time()-row["created"])/step))
    status="CANCELLED" if row["cancelled"] else STEPS[idx]
    return Order(order_id=row["id"],status=status,cart=Cart.model_validate(payload["cart"]),address=payload["address"],created_at=row["created"],timeline=STEPS[:idx+1]+(["CANCELLED"] if row["cancelled"] else []))
def place(uid,confirmation_id,confirm_large_order=False):
    with db.tx(uid) as con:
        p=db.user(con,uid)["profile"];lines,version,c=read_cart(con,uid);cart=cart_build(p,lines,version,c)
        row=con.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?",(confirmation_id,uid)).fetchone()
        if not row or row["consumed"] or row["expires"]<=time.time() or row["version"]!=version or row["total"]!=cart.total:
            raise CommerceError("Invalid, expired, consumed or stale confirmation ID. Preview the cart again.")
        validate_cart(cart,p,c)
        if not cart.items: raise CommerceError("Cart is empty")
        if row["extra"]==1:
            con.execute("UPDATE confirmations SET extra=2 WHERE id=?",(confirmation_id,))
            return Placement(requires_extra_confirmation=True,message=f"Confirm again: total is INR {cart.total}, above the large-order or default budget threshold. Nothing placed.")
        if row["extra"]==2 and not confirm_large_order:
            return Placement(requires_extra_confirmation=True,message="Second explicit confirmation required; set confirm_large_order only after user agrees again.")
        oid="TG-"+secrets.token_hex(5).upper();now=time.time()
        con.execute("INSERT INTO orders VALUES (?,?,?,?,0)",(oid,uid,json.dumps({"cart":cart.model_dump(),"address":p["address"]}),now))
        con.execute("UPDATE confirmations SET consumed=1 WHERE id=?",(confirmation_id,))
        con.execute("UPDATE carts SET items='[]',version=version+1 WHERE user_id=?",(uid,))
        return Placement(order=order_model(con.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()),message="Order placed successfully (simulated).")
def orders(uid):
    with db.tx(uid) as con: return [order_model(r) for r in con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC",(uid,)).fetchall()]
def track(uid,order_id):
    with db.tx(uid) as con:
        row=con.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        if not row: raise CommerceError("Order not found")
        return order_model(row)
def cancel(uid,order_id):
    with db.tx(uid) as con:
        row=con.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        if not row: raise CommerceError("Order not found")
        if order_model(row).status not in ("PLACED","ACCEPTED","CANCELLED"): raise CommerceError("Order can no longer be cancelled")
        con.execute("UPDATE orders SET cancelled=1 WHERE id=?",(order_id,))
        return order_model(con.execute("SELECT * FROM orders WHERE id=?",(order_id,)).fetchone())
