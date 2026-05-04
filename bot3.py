"""Casino Mini App — Flask Backend with PvP Roulette + Stars deposit"""
import sqlite3, json, random, hmac, hashlib, os, time
from functools import wraps
from flask import Flask, request, jsonify, send_from_directory
 
app = Flask(__name__, static_folder='static')
BOT_TOKEN = os.environ.get("BOT_TOKEN","ВАШ_ТОКЕН")
DB_PATH   = os.environ.get("DB_PATH","casebot.db")
 
MINES_OPTIONS        = [1,3,5,7,9,12,15,18,21,24]
HIGH_MINES_THRESHOLD = 9
REAL_CELLS           = 25
LOTTERY_COMMISSION   = 0.05
PVP_COMMISSION       = 0.05
ROULETTE_COMMISSION  = 0.05
ROULETTE_COUNTDOWN   = 30
ROULETTE_MIN_BET     = 10
 
active_mines   = {}
roulette_rooms = {}
roulette_seq   = 0
 
ROULETTE_COLORS = ["#e74c3c","#3498db","#2ecc71","#f39c12","#9b59b6",
                   "#1abc9c","#e67e22","#e91e63","#00bcd4","#8bc34a",
                   "#ff5722","#607d8b","#795548","#ff9800","#673ab7"]
 
def get_db():
    c=sqlite3.connect(DB_PATH); c.row_factory=sqlite3.Row; return c
 
def init_db():
    db=get_db(); c=db.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY,username TEXT,
          balance INTEGER DEFAULT 0,referrals INTEGER DEFAULT 0,
          total_deposit INTEGER DEFAULT 0,referrer_id INTEGER,
          bonus_balance INTEGER DEFAULT 0,total_wagered INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS cases(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT,price INTEGER,prizes TEXT);
        CREATE TABLE IF NOT EXISTS inventory(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,item_name TEXT,value INTEGER);
        CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY,amount INTEGER,
          condition TEXT DEFAULT 'none',condition_value INTEGER DEFAULT 0,
          max_activations INTEGER DEFAULT 0,activations INTEGER DEFAULT 0,used_by TEXT DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS mines_params(mines_count INTEGER PRIMARY KEY,base_mult REAL,increment REAL);
        CREATE TABLE IF NOT EXISTS mines_loss_chance(mines_count INTEGER PRIMARY KEY,loss_chance_pct REAL DEFAULT 0.0);
        CREATE TABLE IF NOT EXISTS withdrawals(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,
          item_name TEXT,value INTEGER,amount INTEGER,status TEXT DEFAULT 'pending',
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS lotteries(id INTEGER PRIMARY KEY AUTOINCREMENT,creator_id INTEGER,
          ticket_price INTEGER DEFAULT 0,max_tickets INTEGER DEFAULT 0,end_time TEXT,
          status TEXT DEFAULT 'active',prize_item_name TEXT,prize_item_value INTEGER,
          winner_id INTEGER,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS lottery_tickets(id INTEGER PRIMARY KEY AUTOINCREMENT,
          lottery_id INTEGER,user_id INTEGER,quantity INTEGER DEFAULT 1,
          purchased_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS duels(id INTEGER PRIMARY KEY AUTOINCREMENT,player1_id INTEGER,
          player2_id INTEGER,bet INTEGER,status TEXT DEFAULT 'waiting',winner_id INTEGER,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS roulette_history(id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_id INTEGER,winner_id INTEGER,pool INTEGER,prize INTEGER,players_json TEXT,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS blocked_users(user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
    """)
    for col in ['referrals','total_deposit','referrer_id','bonus_balance','total_wagered']:
        try: c.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER DEFAULT 0")
        except: pass
    try: c.execute("ALTER TABLE promos ADD COLUMN used_by TEXT DEFAULT '[]'")
    except: pass
    mp={1:(1.05,0.08),3:(1.10,0.12),5:(1.20,0.18),7:(1.30,0.22),9:(1.40,0.28),
        12:(1.55,0.33),15:(1.70,0.38),18:(1.85,0.44),21:(2.00,0.52),24:(2.50,0.65)}
    for m,(b,i) in mp.items(): c.execute("INSERT OR IGNORE INTO mines_params VALUES(?,?,?)",(m,b,i))
    dl={1:0,3:0,5:0,7:2,9:5,12:8,15:10,18:12,21:15,24:20}
    for m,p in dl.items(): c.execute("INSERT OR IGNORE INTO mines_loss_chance VALUES(?,?)",(m,p))
    c.execute("INSERT OR IGNORE INTO settings VALUES('global_rtp','80')")
    db.commit(); db.close()
 
def get_user(uid):
    db=get_db(); r=db.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone(); db.close()
    return dict(r) if r else None
 
def ensure_user(uid,uname):
    db=get_db()
    db.execute("INSERT OR IGNORE INTO users(user_id,username) VALUES(?,?)",(uid,uname or ""))
    db.commit(); r=db.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone(); db.close()
    return dict(r)
 
def add_balance(uid,amount,bonus=False):
    col="bonus_balance" if bonus else "balance"
    db=get_db(); db.execute(f"UPDATE users SET {col}={col}+? WHERE user_id=?",(amount,uid))
    db.commit(); db.close()
 
def spend_balance(uid,amount):
    u=get_user(uid)
    if not u: return False
    bon=u["bonus_balance"] or 0; bal=u["balance"] or 0
    if bon+bal<amount: return False
    db=get_db()
    if bon>=amount:
        db.execute("UPDATE users SET bonus_balance=bonus_balance-? WHERE user_id=?",(amount,uid))
    else:
        ru=amount-bon
        if bon>0: db.execute("UPDATE users SET bonus_balance=0 WHERE user_id=?",(uid,))
        db.execute("UPDATE users SET balance=balance-?,total_wagered=total_wagered+? WHERE user_id=?",(ru,ru,uid))
    db.commit(); db.close(); return True
 
def is_blocked(uid):
    db=get_db(); r=db.execute("SELECT 1 FROM blocked_users WHERE user_id=?",(uid,)).fetchone(); db.close()
    return r is not None
 
def get_setting(k,d=""):
    db=get_db(); r=db.execute("SELECT value FROM settings WHERE key=?",(k,)).fetchone(); db.close()
    return r["value"] if r else d
 
def get_mines_params(m):
    db=get_db(); r=db.execute("SELECT base_mult,increment FROM mines_params WHERE mines_count=?",(m,)).fetchone(); db.close()
    return (r["base_mult"],r["increment"]) if r else (1.0,0.1)
 
def get_loss_chance(m):
    db=get_db(); r=db.execute("SELECT loss_chance_pct FROM mines_loss_chance WHERE mines_count=?",(m,)).fetchone(); db.close()
    return r["loss_chance_pct"] if r else 0.0
 
def verify_tg(init_data):
    try:
        pairs=dict(p.split("=",1) for p in init_data.split("&") if "=" in p)
        got=pairs.pop("hash","")
        check="\n".join(f"{k}={v}" for k,v in sorted(pairs.items()))
        secret=hmac.new(b"WebAppData",BOT_TOKEN.encode(),hashlib.sha256).digest()
        calc=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc,got): return None
        return json.loads(pairs.get("user","{}"))
    except: return None
 
def require_user(f):
    @wraps(f)
    def w(*a,**kw):
        init_data=request.headers.get("X-Telegram-Init-Data","")
        if app.debug:
            dev=request.headers.get("X-Dev-User-Id")
            if dev: return f({"id":int(dev),"username":"dev","first_name":"Dev"},*a,**kw)
        user=verify_tg(init_data)
        if not user: return jsonify({"error":"Unauthorized"}),401
        return f(user,*a,**kw)
    return w
 
# ── Roulette helpers ──────────────────────────────────────────────────────────
def _active_room():
    global roulette_seq
    for rid,room in roulette_rooms.items():
        if room["status"] in ("waiting","countdown"): return rid
    roulette_seq+=1; rid=roulette_seq
    roulette_rooms[rid]={"players":[],"total_pool":0,"status":"waiting",
                         "start_time":None,"winner_uid":None,"spin_degree":0,
                         "prize":0,"commission":0,"created_at":time.time()}
    return rid
 
def _assign_color(room):
    used={p["color"] for p in room["players"]}
    for c in ROULETTE_COLORS:
        if c not in used: return c
    return ROULETTE_COLORS[len(room["players"])%len(ROULETTE_COLORS)]
 
def _do_spin(rid):
    room=roulette_rooms.get(rid)
    if not room or room["status"]=="finished": return
    room["status"]="spinning"
    players=room["players"]
    if not players: return
    total=room["total_pool"]
    r=random.uniform(0,total); cum=0; winner=players[0]
    for p in players:
        cum+=p["bet"]
        if r<=cum: winner=p; break
    commission=int(total*ROULETTE_COMMISSION); prize=total-commission
    add_balance(winner["uid"],prize)
    # Вычисляем угол для анимации
    cum2=0; winner_mid=0
    for p in players:
        sd=(p["bet"]/total)*360
        if p["uid"]==winner["uid"]: winner_mid=cum2+sd/2; break
        cum2+=sd
    target=(270-winner_mid)%360
    room["spin_degree"]=360*8+target
    room["winner_uid"]=winner["uid"]; room["prize"]=prize; room["commission"]=commission
    room["status"]="finished"
    db=get_db()
    db.execute("INSERT INTO roulette_history(room_id,winner_id,pool,prize,players_json) VALUES(?,?,?,?,?)",
               (rid,winner["uid"],total,prize,json.dumps(players)))
    db.commit(); db.close()
 
def _tick(rid):
    room=roulette_rooms.get(rid)
    if not room or room["status"]!="countdown": return
    if time.time()-room["start_time"]>=ROULETTE_COUNTDOWN: _do_spin(rid)
 
# ── Routes ────────────────────────────────────────────────────────────────────
@app.route("/"); 
def index(): return send_from_directory("static","index.html")
@app.route("/static/<path:p>")
def sf(p): return send_from_directory("static",p)
 
@app.route("/api/me",methods=["POST"])
@require_user
def api_me(u): return jsonify(ensure_user(u["id"],u.get("username","")))
 
@app.route("/api/profile",methods=["GET"])
@require_user
def api_profile(u):
    user=get_user(u["id"]); return jsonify(user) if user else (jsonify({"error":"NF"}),404)
 
@app.route("/api/stats",methods=["GET"])
@require_user
def api_stats(u):
    db=get_db()
    uc=db.execute("SELECT COUNT(*) as c FROM users").fetchone()["c"]
    td=db.execute("SELECT COALESCE(SUM(total_deposit),0) as s FROM users").fetchone()["s"]
    wo=db.execute("SELECT COUNT(*) as c FROM withdrawals WHERE status='approved'").fetchone()["c"]
    db.close(); return jsonify({"users":uc,"total_deposit":td,"withdrawals_approved":wo})
 
@app.route("/api/deposit/confirm",methods=["POST"])
@require_user
def api_deposit_confirm(u):
    amount=int(request.json.get("amount",0))
    if amount<1: return jsonify({"error":"Invalid"}),400
    add_balance(u["id"],amount)
    db=get_db(); db.execute("UPDATE users SET total_deposit=total_deposit+? WHERE user_id=?",(amount,u["id"])); db.commit(); db.close()
    user=get_user(u["id"]); return jsonify({"ok":True,"balance":user["balance"],"bonus_balance":user["bonus_balance"],"amount":amount})
 
@app.route("/api/cases",methods=["GET"])
@require_user
def api_cases(u):
    db=get_db(); rows=db.execute("SELECT * FROM cases").fetchall(); db.close()
    res=[]
    for r in rows:
        d=dict(r); d["prizes"]=json.loads(d["prizes"]); res.append(d)
    return jsonify(res)
 
@app.route("/api/cases/open",methods=["POST"])
@require_user
def api_open_case(u):
    uid=u["id"]; cid=request.json.get("case_id")
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    db=get_db(); case=db.execute("SELECT * FROM cases WHERE id=?",(cid,)).fetchone(); db.close()
    if not case: return jsonify({"error":"Не найден"}),404
    user=get_user(uid)
    if (user["balance"] or 0)+(user["bonus_balance"] or 0)<case["price"]:
        return jsonify({"error":"Недостаточно ⭐️"}),400
    spend_balance(uid,case["price"])
    prizes=json.loads(case["prizes"]); wt=sum(p[1] for p in prizes); r=random.randint(1,wt); cum=0
    for name,w,val in prizes:
        cum+=w
        if r<=cum:
            db=get_db(); db.execute("INSERT INTO inventory(user_id,item_name,value) VALUES(?,?,?)",(uid,name,val)); db.commit(); db.close()
            return jsonify({"item":name,"value":val})
    return jsonify({"error":"Ошибка"}),500
 
@app.route("/api/inventory",methods=["GET"])
@require_user
def api_inv(u):
    db=get_db(); rows=db.execute("SELECT * FROM inventory WHERE user_id=?",(u["id"],)).fetchall(); db.close()
    return jsonify([dict(r) for r in rows])
 
@app.route("/api/inventory/sell",methods=["POST"])
@require_user
def api_sell(u):
    uid=u["id"]; iid=request.json.get("inv_id")
    db=get_db(); item=db.execute("SELECT * FROM inventory WHERE id=? AND user_id=?",(iid,uid)).fetchone()
    if not item: db.close(); return jsonify({"error":"НФ"}),404
    db.execute("DELETE FROM inventory WHERE id=?",(iid,)); db.commit(); db.close()
    add_balance(uid,item["value"]); return jsonify({"ok":True,"earned":item["value"]})
 
@app.route("/api/inventory/withdraw",methods=["POST"])
@require_user
def api_wdr(u):
    uid=u["id"]; iid=request.json.get("inv_id")
    db=get_db(); item=db.execute("SELECT * FROM inventory WHERE id=? AND user_id=?",(iid,uid)).fetchone()
    if not item: db.close(); return jsonify({"error":"НФ"}),404
    db.execute("DELETE FROM inventory WHERE id=?",(iid,))
    db.execute("INSERT INTO withdrawals(user_id,item_name,value,amount,status) VALUES(?,?,?,?,?)",
               (uid,item["item_name"],item["value"],item["value"],"pending"))
    db.commit(); db.close(); return jsonify({"ok":True})
 
@app.route("/api/promo/activate",methods=["POST"])
@require_user
def api_promo(u):
    uid=u["id"]; code=(request.json.get("code","") or "").strip().upper()
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    if not code: return jsonify({"error":"Введите код"}),400
    db=get_db(); promo=db.execute("SELECT * FROM promos WHERE code=?",(code,)).fetchone()
    if not promo: db.close(); return jsonify({"error":"Не найден"}),404
    promo=dict(promo)
    ma=promo.get("max_activations") or 0; ca=promo.get("activations") or 0
    if ma>0 and ca>=ma: db.close(); return jsonify({"error":"Исчерпан"}),400
    try: ub=json.loads(promo.get("used_by") or "[]")
    except: ub=[]
    if not isinstance(ub,list): ub=[]
    if uid in ub: db.close(); return jsonify({"error":"Уже активирован"}),400
    user=db.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    if not user: db.close(); return jsonify({"error":"НФ"}),404
    user=dict(user); cond=(promo.get("condition") or "none").strip().lower()
    val=promo.get("condition_value") or 0; amt=promo.get("amount") or 0
    if cond=="deposit" and (user.get("total_deposit") or 0)<val:
        db.close(); return jsonify({"error":f"Нужно пополнить {val}⭐"}),400
    if cond=="referrals" and (user.get("referrals") or 0)<val:
        db.close(); return jsonify({"error":f"Нужно {val} рефералов"}),400
    is_bonus=(cond=="bonus"); col="bonus_balance" if is_bonus else "balance"
    db.execute(f"UPDATE users SET {col}={col}+? WHERE user_id=?",(amt,uid))
    ub.append(uid)
    db.execute("UPDATE promos SET activations=activations+1,used_by=? WHERE code=?",(json.dumps(ub),code))
    db.commit(); db.close()
    label="бонусный баланс" if is_bonus else "баланс"
    return jsonify({"ok":True,"amount":amt,"bonus":is_bonus,"message":f"Зачислено {amt} ⭐️ на {label}"})
 
@app.route("/api/mines/params",methods=["GET"])
@require_user
def api_mp(u):
    db=get_db()
    rows=db.execute("SELECT m.mines_count,m.base_mult,m.increment,COALESCE(l.loss_chance_pct,0) as loss "
                    "FROM mines_params m LEFT JOIN mines_loss_chance l ON m.mines_count=l.mines_count").fetchall()
    db.close(); return jsonify([dict(r) for r in rows])
 
@app.route("/api/mines/start",methods=["POST"])
@require_user
def api_ms(u):
    uid=u["id"]; mines=request.json.get("mines"); bet=request.json.get("bet")
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    if mines not in MINES_OPTIONS: return jsonify({"error":"Неверные мины"}),400
    if not bet or bet<5: return jsonify({"error":"Мин. 5⭐"}),400
    user=get_user(uid)
    if not user or (user["balance"] or 0)+(user["bonus_balance"] or 0)<bet:
        return jsonify({"error":"Недостаточно ⭐️"}),400
    spend_balance(uid,bet)
    bm,inc=get_mines_params(mines); safe=REAL_CELLS-mines
    cells=[False]*REAL_CELLS
    for p in random.sample(range(REAL_CELLS),mines): cells[p]=True
    rtp=int(get_setting("global_rtp","80"))
    doomed=mines>=HIGH_MINES_THRESHOLD and random.random()>rtp/100.0
    active_mines[uid]={"cells":cells,"opened":[False]*REAL_CELLS,"mines":mines,"bet":bet,
                       "multiplier":bm,"increment":inc,"safe":safe,"cnt":0,
                       "doomed":doomed,"doom_at":random.randint(2,4) if doomed else 0}
    return jsonify({"ok":True,"safe_count":safe,"base_mult":bm,"inc":inc})
 
@app.route("/api/mines/open",methods=["POST"])
@require_user
def api_mo(u):
    uid=u["id"]; cell=request.json.get("cell"); g=active_mines.get(uid)
    if not g: return jsonify({"error":"Нет игры"}),400
    if cell is None or g["opened"][cell]: return jsonify({"error":"Открыто"}),400
    is_mine=g["cells"][cell]
    if not is_mine:
        if g["doomed"] and g["cnt"]+1>=g["doom_at"]: is_mine=True
        elif get_loss_chance(g["mines"])>0 and random.random()<get_loss_chance(g["mines"])/100.0: is_mine=True
    if is_mine:
        mp=[i for i,c in enumerate(g["cells"]) if c]; del active_mines[uid]
        return jsonify({"result":"lose","mines":mp,"lost":g["bet"],"opened_cnt":g["cnt"]})
    g["opened"][cell]=True; g["cnt"]+=1; g["multiplier"]+=g["increment"]
    pot=int(g["bet"]*g["multiplier"])
    if g["cnt"]>=g["safe"]:
        add_balance(uid,pot); mp=[i for i,c in enumerate(g["cells"]) if c]; del active_mines[uid]
        return jsonify({"result":"win_all","won":pot,"multiplier":g["multiplier"],"mines":mp})
    return jsonify({"result":"safe","cell":cell,"multiplier":round(g["multiplier"],2),
                    "potential":pot,"opened_cnt":g["cnt"],"safe_count":g["safe"]})
 
@app.route("/api/mines/cashout",methods=["POST"])
@require_user
def api_mc(u):
    uid=u["id"]; g=active_mines.get(uid)
    if not g: return jsonify({"error":"Нет игры"}),400
    if g["cnt"]==0: return jsonify({"error":"Откройте клетку"}),400
    win=int(g["bet"]*g["multiplier"]); mp=[i for i,c in enumerate(g["cells"]) if c]
    add_balance(uid,win); del active_mines[uid]
    return jsonify({"ok":True,"won":win,"multiplier":round(g["multiplier"],2),"mines":mp})
 
@app.route("/api/roulette/state",methods=["GET"])
@require_user
def api_rs(u):
    rid=_active_room(); room=roulette_rooms[rid]; _tick(rid)
    cl=0
    if room["status"]=="countdown" and room["start_time"]:
        cl=max(0,ROULETTE_COUNTDOWN-int(time.time()-room["start_time"]))
    return jsonify({"room_id":rid,"status":room["status"],"players":room["players"],
                    "total_pool":room["total_pool"],"countdown_left":cl,
                    "spin_degree":room.get("spin_degree",0),"winner_uid":room.get("winner_uid"),
                    "prize":room.get("prize",0),"commission":room.get("commission",0),
                    "min_bet":ROULETTE_MIN_BET})
 
@app.route("/api/roulette/join",methods=["POST"])
@require_user
def api_rj(u):
    uid=u["id"]; username=u.get("username") or u.get("first_name") or f"User{uid}"
    bet=int(request.json.get("bet",0))
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    if bet<ROULETTE_MIN_BET: return jsonify({"error":f"Мин. {ROULETTE_MIN_BET}⭐"}),400
    user=get_user(uid)
    if not user or (user["balance"] or 0)+(user["bonus_balance"] or 0)<bet:
        return jsonify({"error":"Недостаточно ⭐️"}),400
    rid=_active_room(); room=roulette_rooms[rid]
    if room["status"] not in ("waiting","countdown"):
        return jsonify({"error":"Рулетка крутится, ждите следующего раунда"}),400
    for p in room["players"]:
        if p["uid"]==uid: return jsonify({"error":"Вы уже участвуете"}),400
    spend_balance(uid,bet); color=_assign_color(room)
    room["players"].append({"uid":uid,"username":username,"bet":bet,"color":color})
    room["total_pool"]+=bet
    if len(room["players"])>=2 and room["status"]=="waiting":
        room["status"]="countdown"; room["start_time"]=time.time()
    _tick(rid)
    return jsonify({"ok":True,"room_id":rid,"color":color})
 
@app.route("/api/roulette/history",methods=["GET"])
@require_user
def api_rh(u):
    db=get_db(); rows=db.execute("SELECT * FROM roulette_history ORDER BY id DESC LIMIT 10").fetchall(); db.close()
    return jsonify([dict(r) for r in rows])
 
@app.route("/api/lotteries",methods=["GET"])
@require_user
def api_lots(u):
    db=get_db()
    rows=db.execute("SELECT l.*,COALESCE((SELECT SUM(quantity) FROM lottery_tickets WHERE lottery_id=l.id),0) as sold "
                    "FROM lotteries l WHERE status='active' ORDER BY id DESC").fetchall()
    db.close(); return jsonify([dict(r) for r in rows])
 
@app.route("/api/lotteries/buy",methods=["POST"])
@require_user
def api_lb(u):
    uid=u["id"]; lid=request.json.get("lottery_id"); qty=max(1,int(request.json.get("quantity",1)))
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    db=get_db(); lot=db.execute("SELECT * FROM lotteries WHERE id=?",(lid,)).fetchone()
    if not lot or lot["status"]!="active": db.close(); return jsonify({"error":"Неактивна"}),400
    lot=dict(lot)
    if lot["ticket_price"]==0:
        if db.execute("SELECT id FROM lottery_tickets WHERE lottery_id=? AND user_id=?",(lid,uid)).fetchone():
            db.close(); return jsonify({"error":"Уже получен"}),400
        qty=1
    total=lot["ticket_price"]*qty; user=get_user(uid)
    if (user["balance"] or 0)+(user["bonus_balance"] or 0)<total:
        db.close(); return jsonify({"error":"Недостаточно ⭐️"}),400
    spend_balance(uid,total); add_balance(lot["creator_id"],total-int(total*LOTTERY_COMMISSION))
    db.execute("INSERT INTO lottery_tickets(lottery_id,user_id,quantity) VALUES(?,?,?)",(lid,uid,qty))
    db.commit(); db.close(); return jsonify({"ok":True,"spent":total,"quantity":qty})
 
@app.route("/api/duels",methods=["GET"])
@require_user
def api_duels(u):
    db=get_db(); rows=db.execute("SELECT * FROM duels WHERE status='waiting' ORDER BY created_at DESC LIMIT 20").fetchall(); db.close()
    return jsonify([dict(r) for r in rows])
 
@app.route("/api/duels/create",methods=["POST"])
@require_user
def api_dc(u):
    uid=u["id"]; bet=int(request.json.get("bet",0))
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    if bet<10: return jsonify({"error":"Мин. 10⭐"}),400
    user=get_user(uid)
    if (user["balance"] or 0)+(user["bonus_balance"] or 0)<bet:
        return jsonify({"error":"Недостаточно ⭐️"}),400
    spend_balance(uid,bet); db=get_db()
    db.execute("INSERT INTO duels(player1_id,bet,status) VALUES(?,?,'waiting')",(uid,bet))
    db.commit(); did=db.execute("SELECT last_insert_rowid()").fetchone()[0]; db.close()
    return jsonify({"ok":True,"duel_id":did})
 
@app.route("/api/duels/join",methods=["POST"])
@require_user
def api_dj(u):
    uid=u["id"]; did=request.json.get("duel_id")
    if is_blocked(uid): return jsonify({"error":"Заблокировано"}),403
    db=get_db(); duel=db.execute("SELECT * FROM duels WHERE id=? AND status='waiting'",(did,)).fetchone()
    if not duel: db.close(); return jsonify({"error":"Неактивна"}),400
    duel=dict(duel)
    if duel["player1_id"]==uid: db.close(); return jsonify({"error":"Нельзя против себя"}),400
    user=get_user(uid)
    if (user["balance"] or 0)+(user["bonus_balance"] or 0)<duel["bet"]:
        db.close(); return jsonify({"error":"Недостаточно ⭐️"}),400
    spend_balance(uid,duel["bet"]); winner=random.choice([duel["player1_id"],uid])
    bank=duel["bet"]*2; com=int(bank*PVP_COMMISSION); prize=bank-com
    add_balance(winner,prize)
    db.execute("UPDATE duels SET player2_id=?,status='finished',winner_id=? WHERE id=?",(uid,winner,did))
    db.commit(); db.close()
    return jsonify({"ok":True,"winner_id":winner,"you_won":winner==uid,"prize":prize,"commission":com})
 
if __name__=="__main__":
    init_db(); app.run(debug=True,port=5000)