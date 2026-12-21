"""Genie uses actual MCP client sessions; deterministic policy owns mutations and confirmations.
Optional LLM interprets unfamiliar phrasing via a planning tool, never authorizes orders.
"""
from __future__ import annotations
import json, re, os, asyncio, logging
from contextlib import asynccontextmanager
from collections import defaultdict
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from . import db, commerce as c
from .catalog import allergen

ALLERGY_WORDS={"peanuts":"peanut","peanut":"peanut","groundnuts":"peanut","groundnut":"peanut",
 "dairy":"dairy","milk":"dairy","gluten":"gluten","wheat":"gluten","soy":"soy","soya":"soy","eggs":"egg","egg":"egg",
 "shellfish":"shellfish","prawns":"shellfish","shrimp":"shellfish","tree nuts":"tree_nut","nuts":"nuts","cashew":"tree_nut","sesame":"sesame"}
NUMBERS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}
NAMES=sorted({re.sub(r"\s+\([^)]*\)$","",d.name).casefold() for d in c.DISHES.values()},key=len,reverse=True)
CUISINES=sorted({r.cuisine.casefold() for r in c.RESTAURANTS.values()},key=len,reverse=True)
RESTAURANT_NAMES=sorted({r.name.casefold() for r in c.RESTAURANTS.values()},key=len,reverse=True)
LIKE_YES=re.compile(r"^(yes|yes please|confirm|confirm order|place order|go ahead|haan|ha|ok|okay|sure)[!. ]*$",re.I)
LOCKS=defaultdict(asyncio.Lock)
LOGGER=logging.getLogger("twiggy.agent")
def parse(text):
    t=text.casefold()
    out={}
    budget=re.search(r"(?:under|below|within|at most|max(?:imum)?|budget(?: of)?)\s*(?:₹|rs\.?\s*|inr\s*)?\s*(\d[\d,]*)\b(?!\s*(?:minutes?|mins?))",t)
    if budget:out["max_total"]=int(budget[1].replace(",",""))
    mins=re.search(r"(\d+)\s*(?:minutes?|mins?)\b",t)
    if mins:out["max_eta_minutes"]=int(mins[1])
    if re.search(r"\bjain\b",t): out["diet"]="jain"
    elif re.search(r"\b(non[- ]?veg(?:etarian)?)\b",t):out["diet"]="nonveg"
    elif re.search(r"\b(vegetarian|veg)\b",t):out["diet"]="veg"
    elif "eggetarian" in t:out["diet"]="eggetarian"
    banned=[]
    # Parse lists of explicitly excluded allergens, including "no peanuts or dairy".
    terms="|".join(re.escape(w) for w in sorted(ALLERGY_WORDS,key=len,reverse=True))
    first=re.compile(r"(?:\bno|\bwithout|\ballergic to|\bavoid|\ballergy to)\s+(?:any\s+)?("+terms+r")\b")
    continuation=re.compile(r"\s*(?:,|/|&|\band\b|\bor\b)\s*(?:(?:and|or|any)\s+)?("+terms+r")\b")
    for match in first.finditer(t):
        banned.append(ALLERGY_WORDS[match[1]])
        pos=match.end()
        while extra:=continuation.match(t,pos):
            banned.append(ALLERGY_WORDS[extra[1]])
            pos=extra.end()
    for word,val in ALLERGY_WORDS.items():
        if re.search(r"\b"+re.escape(word)+r"[- ]free\b",t):
            banned.append(val)
    if banned:out["exclude_allergens"]=sorted(set(banned))
    if any(w in t for w in ("less spicy","not spicy","mild","low spice")):out["max_spice"]=2
    elif "spicy" in t or "extra hot" in t:out["spice_level"]=4
    for n in RESTAURANT_NAMES:
        if n in t:out["restaurant_name"]=n;break
    if "restaurant_name" not in out:
        named=re.search(r"\bfrom\s+([a-z][a-z ]+?\s+\d+)(?:[,.;]|$)",t)
        if named:out["restaurant_name"]=named[1].strip()
    for n in CUISINES:
        if re.search(r"\b"+re.escape(n)+r"\b",t) and n not in ("biryani","desserts"):
            out["cuisine"]=n;break
    if "dessert" in t or "sweet" in t:out["cuisine"]="desserts"
    if "light" in t and "cuisine" not in out:out["cuisine"]="healthy"
    for n in NAMES:
        if re.search(r"\b"+re.escape(n)+r"s?\b",t):out["query"]=n;break
    # Natural aliases for names in the official menu.
    if not out.get("query"):
        for alias,actual in [("chicken biryani","chicken biryani"),("paneer biryani","paneer biryani"),("prawn curry","prawn curry"),
                             ("egg fried rice","egg fried rice"),("paneer","paneer"),("biryani","biryani"),("dosa","dosa"),("noodles","noodles")]:
            if alias in t:out["query"]=actual;break
    quantity=re.search(r"(?:make it|for|order|get me|add|quantity(?: to)?)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",t)
    if quantity:
        x=quantity[1];out["quantity"]=int(x) if x.isdigit() else NUMBERS[x]
    return out

def merge_search_filters(text, extracted, planned):
    """A recognized dish must not be narrowed by invented planner metadata."""
    if extracted.get("query"):
        # A planner can interpret unfamiliar wording, but a known dish name is
        # authoritative. Explicit cuisine is already parsed from the request.
        # A partial, explicitly named restaurant may still be resolved by the LLM.
        planned={k:v for k,v in planned.items() if k=="restaurant_name" and
            re.search(r"\b(?:from|at)\b",text,re.I) and v.casefold() in text.casefold()}
    return {**planned,**extracted}

async def llm_plan(text, state, profile):
    """No secrets/catalogue descriptions in the prompt. Structured tool arguments are revalidated."""
    key=os.environ.get("LLM_API_KEY")
    if not key:return {},{"input_tokens":0,"output_tokens":0,"cost_usd":0,"mode":"deterministic"}
    schema={"type":"object","properties":{"query":{"type":"string"},"cuisine":{"type":"string"},"restaurant_name":{"type":"string"},
        "quantity":{"type":"integer","minimum":1,"maximum":100},"max_total":{"type":"integer","minimum":1,"maximum":100000},
        "max_eta_minutes":{"type":"integer","minimum":1,"maximum":240},"spice_level":{"type":"integer","minimum":0,"maximum":5},
        "max_spice":{"type":"integer","minimum":0,"maximum":5},"diet":{"enum":["veg","jain","eggetarian","nonveg"]},
        "exclude_allergens":{"type":"array","items":{"type":"string"}}},"additionalProperties":False}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp=await client.post(os.environ.get("LLM_BASE_URL","https://api.groq.com/openai/v1").rstrip("/")+"/chat/completions",
              headers={"Authorization":"Bearer "+key},json={"model":os.environ.get("LLM_MODEL","llama-3.3-70b-versatile"),
              "messages":[{"role":"system","content":"You must call interpret_order_intent exactly once. Extract only explicitly stated meal search constraints in the tool. Do not invent quantities, budgets, allergies, or confirmations. Never place orders. Prior context is informational."},
                          {"role":"user","content":json.dumps({"request":text,"context":state.get("filters",{}),"profile":{"diet":profile["diet"],"city":profile["city"]}})}],
              "tools":[{"type":"function","function":{"name":"interpret_order_intent","description":"Extract search filters from the user's words","parameters":schema}}],
              "tool_choice":"required","temperature":0})
            resp.raise_for_status();body=resp.json();parsed=json.loads(body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
            usage=body.get("usage",{});it=usage.get("prompt_tokens",0);ot=usage.get("completion_tokens",0)
            rates=[os.environ.get("LLM_INPUT_USD_PER_MILLION"),os.environ.get("LLM_OUTPUT_USD_PER_MILLION")]
            cost=(it*float(rates[0])+ot*float(rates[1]))/1e6 if all(rates) else None
            # LLM may suggest cuisine/query only. Numeric, diet/allergen constraints come from code / user text.
            return {k:v for k,v in parsed.items() if k in ("query","cuisine","restaurant_name") and isinstance(v,str) and len(v)<=100},{"input_tokens":it,"output_tokens":ot,"cost_usd":cost,"mode":"llm-tool-planner"}
    except httpx.HTTPStatusError as exc:
        # Never log credentials, headers, provider response text, or user messages.
        code="unknown"
        try:
            candidate=exc.response.json().get("error",{}).get("code")
            if isinstance(candidate,str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,60}",candidate): code=candidate
        except (ValueError, AttributeError, TypeError):
            pass
        LOGGER.warning("LLM planner HTTP error: status=%s code=%s; using safe fallback",exc.response.status_code,code)
        return {},{"input_tokens":0,"output_tokens":0,"cost_usd":None,"mode":"fallback-after-llm-error"}
    except Exception as exc:
        LOGGER.warning("LLM planner error: kind=%s; using safe fallback",type(exc).__name__)
        return {},{"input_tokens":0,"output_tokens":0,"cost_usd":None,"mode":"fallback-after-llm-error"}

@asynccontextmanager
async def client_session(token):
    url=os.environ.get("MCP_LOCAL_URL",f"http://127.0.0.1:{os.environ.get('PORT','8000')}/mcp")
    async with httpx.AsyncClient(headers={"Authorization":f"Bearer {token}"},timeout=30,trust_env=False) as http:
        async with streamable_http_client(url,http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                yield session

def tool_json(result):
    if result.isError: raise c.CommerceError(" ".join(getattr(x,"text","") for x in result.content))
    if result.structuredContent is not None:return result.structuredContent
    return json.loads(result.content[0].text)

async def respond(uid,token,text,emit):
    async with LOCKS[uid]:
        history,state=db.conversation(uid)
        p=c.profile(uid)
        history.append({"role":"user","text":text})
        metrics={"input_tokens":0,"output_tokens":0,"cost_usd":0,"mode":"deterministic"}
        tools=0
        async with client_session(token) as session:
            async def call(name,**args):
                nonlocal tools
                tools+=1;await emit({"type":"tool","name":name,"status":"running","input":args})
                try:
                    result=tool_json(await session.call_tool(name,args))
                    await emit({"type":"tool","name":name,"status":"done"})
                    return result
                except Exception as exc:
                    await emit({"type":"tool","name":name,"status":"error","error":str(exc)[:200]})
                    raise
            async def preview_text():
                pr=await call("preview_order")
                state["confirmation_id"]=pr["confirmation_id"];state["awaiting"]="first"
                cart=pr["cart"]
                items=", ".join(f'{i["quantity"]} × {i["name"]}' for i in cart["items"])
                extra=" This exceeds your budget or ₹2,000, so I will ask twice." if pr["requires_extra_confirmation"] else ""
                return f"Cart ready: {items}. Total ₹{cart['total']}, estimated delivery {cart['eta_minutes']} min. Delivery: {pr['address']}.{extra} Say yes to confirm. No order has been placed."
            t=text.strip().casefold();reply="";kind="message"
            try:
                if LIKE_YES.fullmatch(text.strip()):
                    if not state.get("confirmation_id"):reply="There is no pending order preview. What would you like to eat?";kind="clarify"
                    else:
                        res=await call("place_order",confirmation_id=state["confirmation_id"],confirm_large_order=state.get("awaiting")=="second")
                        if res["requires_extra_confirmation"]:
                            state["awaiting"]="second";reply=res["message"]+" Say yes again to confirm the total.";kind="extra_confirm"
                        else:
                            o=res["order"];state["last_order"]=o["order_id"];state.pop("confirmation_id",None);state.pop("awaiting",None);state.pop("filters",None)
                            reply=f"Order {o['order_id']} placed! Status: {o['status']}. Track it here anytime.";kind="placed"
                elif t in ("no","no thanks","don't order","do not order","not now"):
                    state.pop("confirmation_id",None);state.pop("awaiting",None)
                    reply="I won't place the order. Your cart is still available.";kind="declined"
                elif "track" in t or "where is my order" in t or "order status" in t or "cancel order" in t:
                    match=re.search(r"TG-[0-9A-Fa-f]+",text,re.I);oid=match[0].upper() if match else state.get("last_order")
                    if not oid and c.orders(uid):oid=c.orders(uid)[0].order_id
                    if not oid:reply="Which order ID should I use?";kind="clarify"
                    else:
                        o=await call("cancel_order" if "cancel" in t else "track_order",order_id=oid)
                        reply=f"Order {o['order_id']}: {o['status']}.";kind="status"
                elif re.fullmatch(r"(?:clear|empty)(?: the| my)? cart[!. ]*|remove everything[!. ]*",t):
                    await call("add_to_cart",action="clear");state.pop("confirmation_id",None);state.pop("awaiting",None);state.pop("filters",None);state.pop("clarify_filters",None);reply="Your cart is empty.";kind="cart"
                elif "usual" in t or "reorder" in t or "same as last" in t:
                    past=next((o for o in c.orders(uid) if o.status!="CANCELLED"),None)
                    if past is None:reply="I don't have a previous order to repeat. What would you like to eat?";kind="clarify"
                    else:
                        for i,line in enumerate(past.cart.items):
                            await call("add_to_cart",dish_id=line.dish_id,quantity=line.quantity,action="replace" if i==0 else "add",
                                allow_budget_override=past.cart.total>p["budget"])
                        reply="Based on your most recent order. "+await preview_text();kind="preview"
                elif "view cart" in t or "in my cart" in t or t=="cart":
                    cart=await call("view_cart")
                    reply=f"Your cart has {len(cart['items'])} items, total ₹{cart['total']}.";kind="cart"
                else:
                    state.pop("confirmation_id",None);state.pop("awaiting",None)
                    current=await call("view_cart")
                    extracted=parse(text)
                    qty=extracted.get("quantity",1)
                    if qty<1 or qty>100: raise c.CommerceError("Quantity must be 1–100")
                    if re.search(r"\b(make it|make that|quantity)\b",t):
                        if not current["items"]:reply="Your cart is empty. Which dish would you like to add?";kind="clarify"
                        elif len(current["items"])!=1:reply="Which dish would you like to change the quantity of?";kind="clarify"
                        else:
                            line=current["items"][0]
                            await call("add_to_cart",dish_id=line["dish_id"],quantity=qty,action="set",allow_budget_override=qty>1)
                            reply=await preview_text();kind="preview"
                    elif re.search(r"\b(swap|replace|less spicy)\b",t) and current["items"]:
                        old=current["items"][0]
                        filters={**state.get("filters",{}),**extracted}
                        filters.pop("query",None);filters.pop("spice_level",None)
                        filters.pop("restaurant_name",None);filters["max_spice"]=min(extracted.get("max_spice",2),max(0,old["spice_level"]-1))
                        qty=old["quantity"];filters["quantity"]=qty
                        result=await call("search_restaurants",**filters)
                        matches=[d for r in result["restaurants"] for d in r["matches"] if d["dish_id"]!=old["dish_id"]]
                        if not matches:reply="I couldn't find a suitable less-spicy replacement. Would you like a different cuisine?";kind="alternative"
                        else:
                            chosen=matches[0]; args={k:v for k,v in filters.items() if k in ("diet","exclude_allergens","max_total","max_eta_minutes","max_spice","allow_budget_override")}
                            await call("add_to_cart",dish_id=chosen["dish_id"],action="replace",quantity=qty,**args)
                            state["filters"]=filters;reply=await preview_text();kind="preview"
                    else:
                        specific=any(k in extracted for k in ("query","cuisine","restaurant_name","diet","max_total","max_eta_minutes","spice_level","max_spice","exclude_allergens"))
                        if not specific:
                            reply="What would you prefer: a cuisine, a dish, or a budget?";kind="clarify"
                        else:
                            # Merge clarifying follow-up restrictions only if no existing cart.
                            planned,metrics=await llm_plan(text,state,p)
                            filters=merge_search_filters(text,extracted,planned)
                            if state.get("clarify_filters") and not current["items"]:filters={**state.pop("clarify_filters"),**filters}
                            if qty>1 and "max_total" not in filters:filters["allow_budget_override"]=True
                            if filters.get("max_total",0)>p["budget"]:filters["allow_budget_override"]=True
                            result=await call("search_restaurants",**filters)
                            if not result["restaurants"]:
                                alt=dict(filters);alt.pop("query",None);alt.pop("restaurant_name",None)
                                alternative=await call("search_restaurants",**alt)
                                if alternative["restaurants"]:
                                    d=alternative["restaurants"][0]["matches"][0]
                                    reply=f"I couldn't find that exact request within your safety and delivery constraints. A suitable alternative is {d['name']} at ₹{d['price']}. Would you like to ask for that dish?"
                                else: reply="I couldn't find a dish that meets your stated restrictions. I won't relax your diet, allergens, or budget. Would you like to change cuisine or delivery time?"
                                state["clarify_filters"]={k:v for k,v in filters.items() if k in ("diet","exclude_allergens","max_total","max_eta_minutes")}
                                kind="alternative"
                            else:
                                hit=result["restaurants"][0];d=hit["matches"][0]
                                # Verify the chosen ID is visible in a fresh menu response.
                                menu=await call("get_menu",restaurant_id=hit["restaurant_id"],query=filters.get("query",""))
                                if not any(x["dish_id"]==d["dish_id"] for x in menu["dishes"]):raise c.CommerceError("Dish no longer available")
                                args={k:v for k,v in filters.items() if k in ("diet","exclude_allergens","max_total","max_eta_minutes","spice_level","max_spice","allow_budget_override")}
                                await call("add_to_cart",dish_id=d["dish_id"],quantity=qty,action="replace" if current["items"] else "add",**args)
                                state["filters"]=filters;reply=await preview_text();kind="preview"
            except c.CommerceError as exc:
                reply=f"I couldn't complete that safely: {str(exc)[:400]}. Nothing new was ordered.";kind="alternative"
                state.pop("confirmation_id",None)
            history.append({"role":"assistant","text":reply});db.save_conversation(uid,history,state)
            await emit({"type":"metrics","kind":kind,"tool_calls":tools,**metrics})
            # Stream reply in small chunks; actual tool statuses were sent as they happened.
            for part in re.findall(r"\S+\s*",reply):
                await emit({"type":"delta","text":part})
            await emit({"type":"done","kind":kind,"reply":reply})
