"""美股戰情室：S&P 500 成分股即時篩選。
用法：python us.py page            產生網頁(site/index.html)
      python us.py loop 00:30      更新到指定時間(台北)，結果推到 live 分支
"""
import csv, glob, json, os, subprocess, sys, tempfile, time
from datetime import date, datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
INDEXES = (("^GSPC", "S&P 500 指數"), ("^IXIC", "NASDAQ 指數"), ("^SOX", "費城半導體指數"))

# 官方 S&P 500 板塊指數(市值加權)
SECTORS = {"能源": "^GSPE", "原物料": "^SP500-15", "工業": "^SP500-20", "非必需消費": "^SP500-25",
           "必需消費": "^SP500-30", "醫療保健": "^SP500-35", "金融": "^SP500-40", "資訊科技": "^SP500-45",
           "通訊服務": "^SP500-50", "公用事業": "^SP500-55", "房地產": "^SP500-60"}

def quote_change(sym, T):
    """歷史日線缺資料時，改讀該指數的報價；交易日須與 T 相同。"""
    import yfinance as yf
    q = yf.Ticker(sym).info
    day = datetime.fromtimestamp(q["regularMarketTime"], timezone(timedelta(hours=-5))).date().isoformat()
    if day != T:
        raise ValueError(f"報價日期 {day} 與 {T} 不符")
    price, prev = q["regularMarketPrice"], q.get("regularMarketPreviousClose") or q["previousClose"]
    return 100 * (price / prev - 1)

def sector_changes(data, T):
    """板塊指數當日漲跌幅：先用日線，不足時改用報價；都失敗則為 None。"""
    out = []
    for name, sym in SECTORS.items():
        h = data.get(sym)
        v = None
        if h and len(h) > 1 and h[-1][0] == T:
            v = 100 * (h[-1][1] / h[-2][1] - 1)
        else:
            try:
                v = quote_change(sym, T)
            except Exception as e:
                print("板塊指數抓取失敗：", name, sym, "日線最後日期", h[-1][0] if h else "無", "｜", repr(e))
        out.append([name, None if v is None else round(v, 2)])
    return sorted(out, key=lambda x: (x[1] is None, -(x[1] or 0)))

def constituents():
    """讀取目錄內含『股票代號』欄位的 CSV。"""
    for path in sorted(glob.glob("*.csv")):
        for enc in ("utf-8-sig", "cp950"):
            try:
                with open(path, encoding=enc, newline="") as f:
                    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]
                break
            except UnicodeDecodeError:
                rows = []
        if rows and "股票代號" in rows[0]:
            return {r["股票代號"]: (r["企業名稱"], r["產業板塊"], r["子產業"]) for r in rows if r["股票代號"]}
    sys.exit("找不到成分股清單 CSV")

def yahoo(sym):
    return sym.replace(".", "-")

def download(symbols):
    """回傳 {代號: [(日期, 收盤, 成交量), ...]}，盤中最後一筆即目前價量。"""
    import yfinance as yf
    out = {}
    for attempt in range(3):
        need = [s for s in symbols if s not in out]
        if not need:
            break
        if attempt:
            time.sleep(20 * attempt)
        df = yf.download([yahoo(s) for s in need], period="1y", interval="1d", auto_adjust=False,
                         group_by="ticker", progress=False, threads=True)
        for s in need:
            try:
                sub = df[yahoo(s)][["Close", "Volume"]].dropna()
            except KeyError:
                continue
            if len(sub):
                out[s] = [(d.strftime("%Y-%m-%d"), float(c), float(v))
                          for d, c, v in zip(sub.index, sub["Close"], sub["Volume"])]
    return out

def upper(values):
    """布林上軌：20期均值 + 2倍標準差。"""
    if len(values) < 20:
        return None
    w = values[-20:]
    m = sum(w) / 20
    return m + 2 * (sum((x - m) ** 2 for x in w) / 20) ** .5

def week(d):
    return date.fromisoformat(d).isocalendar()[:2]

def build(info, data):
    last = [data[s][-1][0] for s in info if s in data]
    T = max(set(last), key=last.count)
    live = {s: data[s] for s in info if s in data and data[s][-1][0] == T and len(data[s]) > 1}
    if len(live) < len(info) * .8:
        raise RuntimeError(f"只取得 {len(live)}/{len(info)} 檔，不發布")
    value = {s: h[-1][1] * h[-1][2] for s, h in live.items()}
    rank = {s: i + 1 for i, s in enumerate(sorted(value, key=value.get, reverse=True))}
    rows, adv, dec, flat = [], 0, 0, 0
    for s, h in live.items():
        name, sector, sub = info[s]
        now, prev, vol, pv = h[-1][1], h[-2][1], h[-1][2], h[-2][2]
        chgp = 100 * (now / prev - 1)
        adv += now > prev; dec += now < prev; flat += now == prev
        closes = [c for _, c, _ in h]
        weekly = {}
        for d, c, _ in h:
            weekly[week(d)] = c                  # 各週最後收盤(本週＝目前價)
        du, wu = upper(closes), upper([weekly[w] for w in sorted(weekly)])
        if du is None or wu is None or len(closes) < 61:
            continue
        high = max(closes[-61:-1])               # 不含今日
        dd, dw, dh = 100 * (du - now) / du, 100 * (wu - now) / wu, 100 * (high - now) / high
        if not (-11 < dd < 6 and -11 < dw < 10 and -10 < dh < 10):
            continue
        before = [w for w in weekly if w < week(T)]
        wp = 100 * (now / weekly[max(before)] - 1) if before else None
        mp = 100 * (now / h[-21][1] - 1) if len(h) > 20 else None      # 近20個交易日
        qp = 100 * (now / h[-61][1] - 1) if len(h) > 60 else None      # 近60個交易日
        rows.append(dict(name=name, code=s, price=round(now, 2), chg=round(now - prev, 2), chgp=round(chgp, 2),
                         wp=None if wp is None else round(wp, 2),
                         mp=None if mp is None else round(mp, 2), qp=None if qp is None else round(qp, 2), vol=round(vol / 1e4, 1), amt=round(value[s] / 1e8, 2), vr=round(vol / pv, 2) if pv else None,
                         ind=sector, sub=sub, prank=rank[s], dd=round(dd, 1), dw=round(dw, 1), dh=round(dh, 1), above=dw < 0))
    rows.sort(key=lambda r: r["prank"])
    cards = []
    for sym, name in INDEXES:
        h = data.get(sym)
        if h and len(h) > 1:
            v, p = h[-1][1], h[-2][1]
            cards.append(dict(name=name, d=h[-1][0], v=round(v, 2), chg=round(v - p, 2),
                              chgp=100 * (v / p - 1), line=[round(c, 2) for _, c, _ in h[-60:]]))
    now = datetime.now(TZ)
    return dict(stamp=now.isoformat(), time=f"{now:%m/%d %H:%M}", mdate=T, rows=rows, cards=cards,
                adv=adv, dec=dec, flat=flat, total=len(live),
                sectors=sector_changes(data, T))

def snapshot():
    info = constituents()
    data = download(list(info) + [s for s, _ in INDEXES] + list(SECTORS.values()))
    d = build(info, data)
    print(f"{d['time']} 美股交易日 {d['mdate']}，取得 {d['total']} 檔，符合 {len(d['rows'])} 檔", flush=True)
    return d

def publish(data):
    """live 分支只保留最新一筆。"""
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"]
    with tempfile.TemporaryDirectory() as d:
        with open(f"{d}/live.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        for args in (["init", "-q"], ["add", "live.json"],
                     ["-c", "user.name=github-actions[bot]",
                      "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                      "commit", "-qm", "live"],
                     ["push", "-qf", f"https://x-access-token:{token}@github.com/{repo}.git", "HEAD:live"]):
            if subprocess.run(["git", "-C", d, *args], capture_output=True).returncode:
                raise RuntimeError(f"git {args[0]} 失敗")

def slots(now):
    """本場次的更新時間：21:00 起每30分鐘到 05:00，另加 05:15 收盤確認。"""
    start = now.replace(hour=21, minute=0, second=0, microsecond=0)
    if now.hour < 12:
        start -= timedelta(days=1)
    return [start + timedelta(minutes=30 * i) for i in range(17)] + [start + timedelta(hours=8, minutes=15)]

def segment(now, until):
    """回傳本段要執行的時間；until 是台北時間 HH:MM。"""
    plan = slots(now)
    if plan[0].weekday() >= 5:                   # 週六、週日晚上沒有美股場次：只建網頁
        return []
    if plan[0] - now > timedelta(hours=3):       # 白天手動執行：只建網頁
        return []
    h, m = map(int, until.split(":"))
    end = plan[0].replace(hour=h, minute=m)
    if h < 12:
        end += timedelta(days=1)
    begin = end.replace(hour=1, minute=0) if h == 5 else plan[0]
    if h == 5:
        end += timedelta(minutes=15)
    part = [t for t in plan if begin <= t <= end]
    past = [t for t in part if t <= now]
    return past[-1:] + [t for t in part if t > now]

def loop(until):
    for t in segment(datetime.now(TZ), until):
        time.sleep(max(0, (t - datetime.now(TZ)).total_seconds()))
        try:
            publish(snapshot())
        except Exception as e:
            print("本次更新失敗：", repr(e), flush=True)

PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="robots" content="noindex,nofollow">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>美股戰情室</title>
<style>
body{font-family:system-ui,"Noto Sans TC",sans-serif;background:#07132b;color:#e6ecf7;margin:0;padding:14px;font-size:14px}
h1{font-size:1.25rem;margin:10px 0}.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px}
.card{background:#0c1d3f;border:1px solid #26416e;border-radius:8px;padding:10px}.card b{font-size:1.4rem}
.u{color:#ff5b5b}.d{color:#3fdc84}small{color:#93a4c4}svg{width:100%;height:60px}
.bar{display:flex;height:12px;margin:4px 0}.bar i{display:block}.row{display:flex;justify-content:space-between}
button,input{background:#0c1d3f;color:#e6ecf7;border:1px solid #3a5a93;border-radius:16px;padding:6px 14px;margin:0 6px 8px 0}
button.on{background:#1668c7}.s{overflow-x:auto}table{border-collapse:collapse;width:100%;white-space:nowrap}
th,td{padding:5px 8px;border-bottom:1px solid #1d3358;text-align:right}th{cursor:pointer;color:#a9bbdc;background:#102650}
td:nth-child(1),td:nth-child(11),td:nth-child(12),th:nth-child(1),th:nth-child(11),th:nth-child(12){text-align:left}
tr.fav{background:#4a3c12}.hot{background:#b3262e;color:#fff}.vr{background:#c99400;color:#fff}.star{cursor:pointer}.y{color:#ffd21f}
</style></head><body>
<h1>美股戰情室（S&amp;P 500）</h1><p id="meta"></p>
<p><button id="ref">手動更新</button> <small id="st"></small></p>
<div class="g" id="cards"></div>
<h1>證券焦點監控</h1>
<div><button data-f="chgp">漲幅 &gt; 3%</button><button data-f="dw">距周上軌% &lt; 0</button><input id="q" placeholder="搜尋代碼或名稱"></div>
<div class="s"><table><thead><tr id="h"></tr></thead><tbody id="b"></tbody></table></div>
<p><small>名單：S&amp;P 500 成分股中，距日上軌介於-11%～6%、距周上軌介於-11%～10%、距60日高介於-10%～10%（皆不含端點），每次更新重新計算。
上軌＝20期均值＋2倍標準差（含目前價格）；60日高不含今日。成交值排名＝成交價×成交股數，在全部成分股中排名。月漲幅＝近20個交易日漲幅，季漲幅＝近60個交易日漲幅。漲紅跌綠。
<span class="y">★</span>＝漲幅&gt;3% 且周漲幅&lt;20% 且昨量比&gt;1。板塊漲跌幅取官方 S&amp;P 500 板塊指數（市值加權）。行情來源 Yahoo Finance，可能延遲。非投資建議。</small></p>
<script>
let D=__DATA__; const REPO="__REPO__", $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const cls=v=>v>0?"u":v<0?"d":"", sg=v=>v==null?"-":(v>0?"+":"")+v.toFixed(2), fm=v=>v==null?"-":v.toLocaleString();
function spark(a){if(a.length<2)return"";const lo=Math.min(...a),hi=Math.max(...a);
 return `<svg viewBox="0 0 100 40" preserveAspectRatio="none"><polyline fill="none" stroke="${a.at(-1)>=a[0]?"#ff5b5b":"#3fdc84"}" stroke-width="1" points="${a.map((v,i)=>`${100*i/(a.length-1)},${38-36*(v-lo)/(hi-lo||1)}`).join(" ")}"/></svg>`}
function header(){
 $("meta").textContent=`美股交易日 ${D.mdate}｜資料時間 ${D.time}（台北）｜符合 ${D.rows.length} 檔`;
 const t=D.total||1;
 $("cards").innerHTML=D.cards.map(c=>`<div class="card">${esc(c.name)} <small>${c.d}</small><br><b class="${cls(c.chg)}">${fm(c.v)}</b> <span class="${cls(c.chg)}">${sg(c.chg)} (${sg(c.chgp)}%)</span>${spark(c.line)}<br><small>近60日收盤</small></div>`).join("")
 +`<div class="card">S&amp;P 500 漲跌家數<p><span class="u">上漲 ${D.adv}</span>　平盤 ${D.flat}　<span class="d">下跌 ${D.dec}</span></p><span class="bar"><i style="width:${100*D.adv/t}%;background:#ff4d4f"></i><i style="width:${100*D.flat/t}%;background:#667"></i><i style="width:${100*D.dec/t}%;background:#2fbf71"></i></span><small>統計 ${D.total} 檔</small></div>`
 +`<div class="card">各板塊漲跌幅${D.sectors.map(([n,v])=>`<div class="row"><span>${esc(n)}</span><span class="${cls(v)}">${sg(v)}%</span></div>`).join("")}</div>`;
}
const COL=[["name","商品"],["code","代碼"],["price","成交"],["chg","漲跌"],["chgp","漲幅%"],["wp","周漲幅%"],["mp","月漲幅%"],["qp","季漲幅%"],["vol","成交量(萬股)"],["vr","昨量比"],["ind","類股"],["sub","細產業"],["amt","成交值(億美元)"],["prank","成交值排名"],["dd","距日上軌%"],["dw","距周上軌%"],["dh","距60日高%"]];
const TEST={chgp:r=>r.chgp>3,dw:r=>r.above}, on=new Set(); let key="prank",dir=1,fav=new Set();
try{fav=new Set(JSON.parse(localStorage.getItem("usfav")||"[]"))}catch(e){}
const hit=r=>r.chgp>3&&r.wp!=null&&r.wp<20&&r.vr!=null&&r.vr>1;
function draw(){const q=$("q").value.trim().toUpperCase();
 const rows=D.rows.filter(r=>[...on].every(f=>TEST[f](r))&&(!q||r.code.includes(q)||r.name.toUpperCase().includes(q)))
  .sort((a,b)=>dir*(typeof a[key]=="string"?a[key].localeCompare(b[key],"zh-Hant"):(a[key]??-1e9)-(b[key]??-1e9)));
 $("h").innerHTML=COL.map(([k,n])=>`<th data-k="${k}">${n}${k==key?(dir>0?" ▲":" ▼"):""}</th>`).join("");
 $("b").innerHTML=rows.map(r=>`<tr class="${fav.has(r.code)?"fav":""}"><td><span class="star${hit(r)?" y":""}" data-c="${esc(r.code)}">${hit(r)||fav.has(r.code)?"★":"☆"}</span> ${esc(r.name)}</td><td>${esc(r.code)}</td><td>${fm(r.price)}</td><td class="${cls(r.chg)}">${sg(r.chg)}</td><td class="${r.chgp>3?"hot":cls(r.chgp)}">${sg(r.chgp)}</td><td class="${cls(r.wp)}">${sg(r.wp)}</td><td class="${cls(r.mp)}">${sg(r.mp)}</td><td class="${cls(r.qp)}">${sg(r.qp)}</td><td>${fm(r.vol)}</td><td class="${r.vr>=2?"vr":""}">${r.vr??"-"}</td><td>${esc(r.ind)}</td><td>${esc(r.sub)}</td><td>${fm(r.amt)}</td><td>${r.prank}</td><td>${r.dd.toFixed(1)}</td><td>${r.dw.toFixed(1)}</td><td>${r.dh.toFixed(1)}</td></tr>`).join("")||`<tr><td colspan="17">沒有符合條件的股票</td></tr>`}
document.addEventListener("click",e=>{const t=e.target,d=t.dataset;
 if(d.k){dir=key==d.k?-dir:1;key=d.k}else if(d.f){on.has(d.f)?on.delete(d.f):on.add(d.f);t.classList.toggle("on")}
 else if(d.c){fav.has(d.c)?fav.delete(d.c):fav.add(d.c);try{localStorage.setItem("usfav",JSON.stringify([...fav]))}catch(x){}}else return;draw()});
async function poll(manual){
 const say=m=>{if(manual)$("st").textContent=m};
 try{const r=await fetch(`https://api.github.com/repos/${REPO}/contents/live.json?ref=live&t=${Date.now()}`,{headers:{Accept:"application/vnd.github.raw+json"},cache:"no-store"});
  if(r.status==403||r.status==429)return say("查詢太頻繁，GitHub 暫時限制，請稍後再試");
  if(!r.ok)return say(r.status==404?"目前沒有盤中資料":"更新失敗("+r.status+")");
  const L=await r.json();
  if(Date.parse(L.stamp)<=Date.parse(D.stamp))return say(`已是最新資料（${D.time}）`);
  D=L;header();draw();say(`已更新至 ${L.time}`)
 }catch(e){say("連線失敗，請檢查網路")}}
$("ref").addEventListener("click",async()=>{const b=$("ref");b.disabled=true;$("st").textContent="更新中…";await poll(true);setTimeout(()=>b.disabled=false,10000)});
$("q").addEventListener("input",draw); header(); draw(); poll(); setInterval(poll,90000);
</script></body></html>
"""

def page(data):
    os.makedirs("site", exist_ok=True)
    html = PAGE.replace("__REPO__", os.environ.get("GITHUB_REPOSITORY", "faxer-11/us-market-live"))
    with open("site/index.html", "w", encoding="utf-8") as f:
        f.write(html.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")))

if __name__ == "__main__":
    if sys.argv[1] == "page":
        page(snapshot())
    else:
        loop(sys.argv[2])
