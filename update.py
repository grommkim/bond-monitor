#!/usr/bin/env python3
"""
채권 시장 모니터 — HTML 대시보드
평일 하루 2회(오전 9시·오후 3시) 자동 업데이트
"""

import html as _html, json, os, re, subprocess, sys
from datetime import date, datetime, timedelta, timezone

try:
    import requests
except ImportError:
    sys.exit("pip3 install requests 를 먼저 실행하세요.")

def fetch_us_rates():
    """미국 국채 금리 수집 — 미재무부XML → Stooq → yfinance 순 폴백"""
    import csv, io, xml.etree.ElementTree as ET
    from datetime import date as _date, timedelta
    print("[ 미국 국채 금리 수집 ]")
    rates = {}

    # ── 1순위: 미국 재무부 직접 XML API ─────────────────────────────
    # FRED/yfinance 보다 원천 데이터 — 미 재무부가 직접 제공하는 공식 수익률 곡선
    try:
        today = _date.today()
        # 당월 + 전월 모두 가져와서 최근 2일 데이터 확보
        months = sorted({today.strftime("%Y%m"), (today - timedelta(days=35)).strftime("%Y%m")})
        d_ns = "http://schemas.microsoft.com/ado/2007/08/dataservices"
        m_ns = "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
        atom_ns = "http://www.w3.org/2005/Atom"
        entries = []
        for ym in months:
            url = (f"https://home.treasury.gov/resource-center/data-chart-center/"
                   f"interest-rates/pages/xml?data=daily_treasury_yield_curve"
                   f"&field_tdr_date_value={ym}")
            resp = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(resp.text)
            # Atom feed: <entry><content><m:properties><d:BC_10YEAR>...
            for entry in root.findall(f"{{{atom_ns}}}entry"):
                content = entry.find(f"{{{atom_ns}}}content")
                if content is None: continue
                props = content.find(f"{{{m_ns}}}properties")
                if props is None: continue
                raw_date = props.find(f"{{{d_ns}}}NEW_DATE")
                y2  = props.find(f"{{{d_ns}}}BC_2YEAR")
                y10 = props.find(f"{{{d_ns}}}BC_10YEAR")
                y30 = props.find(f"{{{d_ns}}}BC_30YEAR")
                if raw_date is not None and y10 is not None and y10.text and y10.text.strip():
                    date_str = raw_date.text[:10]
                    entries.append({
                        "date": date_str,
                        "2Y":  float(y2.text)  if y2  and y2.text  and y2.text.strip()  else None,
                        "10Y": float(y10.text),
                        "30Y": float(y30.text) if y30 and y30.text and y30.text.strip() else None,
                    })
        entries.sort(key=lambda x: x["date"])
        entries.sort(key=lambda x: x["date"])
        print(f"  미재무부 entries: {len(entries)}건")
        if len(entries) >= 2:
            last, prev_e = entries[-1], entries[-2]
            for tenor in ("10Y", "2Y", "30Y"):
                c, p = last.get(tenor), prev_e.get(tenor)
                if c and p:
                    chg = round((c - p) * 100, 1)
                    rates[tenor] = {"rate": c, "chg_bps": chg, "date": last["date"]}
                    print(f"  {tenor}: {c:.3f}% ({chg:+.1f}bps) [{last['date']}] [미재무부]")
            if rates.get("10Y"):
                return rates
    except Exception as e:
        print(f"  미재무부 XML 오류: {e}")

    # ── 2순위: Stooq ─────────────────────────────────────────────────
    stooq_ok = 0
    for tenor, symbol in [("10Y", "10us.b"), ("2Y", "2us.b"), ("30Y", "30us.b")]:
        url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
        try:
            resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            rows = [r for r in csv.DictReader(io.StringIO(resp.text))
                    if r.get("Close") and r["Close"] != "null"]
            if len(rows) >= 2:
                curr = float(rows[-1]["Close"])
                prev = float(rows[-2]["Close"])
                chg  = round((curr - prev) * 100, 1)
                rate_date = rows[-1].get("Date", "")
                rates[tenor] = {"rate": curr, "chg_bps": chg, "date": rate_date}
                print(f"  {tenor}: {curr:.3f}% ({chg:+.1f}bps) [{rate_date}] [Stooq]")
                stooq_ok += 1
        except Exception as e:
            print(f"  {tenor} Stooq 오류: {e}")
    if stooq_ok > 0 and rates.get("10Y"):
        return rates

    # ── 3순위: yfinance (10Y·30Y만 — ^IRX는 13주T-bill이라 2Y 아님) ──
    try:
        import yfinance as yf
        tickers = {"10Y": "^TNX", "30Y": "^TYX"}  # 2Y는 yfinance에 정확한 티커 없음
        for tenor, sym in tickers.items():
            hist = yf.Ticker(sym).history(period="5d", interval="1d", auto_adjust=False)
            closes = hist["Close"].dropna().tolist()
            if len(closes) >= 2:
                curr = round(closes[-1], 3)
                prev = round(closes[-2], 3)
                chg  = round((curr - prev) * 100, 1)
                rate_date = str(hist.index[-1].date())
                rates[tenor] = {"rate": curr, "chg_bps": chg, "date": rate_date}
                print(f"  {tenor}: {curr:.3f}% ({chg:+.1f}bps) [{rate_date}] [yfinance]")
        if rates.get("10Y"):
            return rates
    except Exception as e:
        print(f"  yfinance 오류: {e}")

    return rates


def fetch_kr_bond_rate():
    """Stooq에서 한국 국채 10Y 금리 수집 (야간선물 방향성 참고용)"""
    import csv, io
    try:
        url = "https://stooq.com/q/d/l/?s=10kr.b&i=d"
        resp = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        rows = [r for r in csv.DictReader(io.StringIO(resp.text))
                if r.get("Close") and r["Close"] != "null"]
        if len(rows) >= 2:
            curr = float(rows[-1]["Close"])
            prev = float(rows[-2]["Close"])
            chg  = round((curr - prev) * 100, 1)
            print(f"  한국 국채 10Y: {curr:.3f}% ({chg:+.1f}bps)")
            return {"rate": curr, "chg_bps": chg, "date": rows[-1].get("Date", "")}
    except Exception as e:
        print(f"  한국 국채 10Y 오류: {e}")
    return {}



# 이벤트 감지 키워드 (우선순위 순서)
_EVENT_KW = [
    ("buyback",   ["treasury buyback","treasury buy-back","treasury buy back",
                   "재무부 바이백","국채 바이백","국채 매입 프로그램"],            "재무부 바이백"),
    ("warsh",     ["warsh","워시","kevin warsh","매파 본색"],                 "워시 발언"),
    ("wgbi",      ["WGBI","wgbi","세계국채지수","채권지수 편입","wgbi 편입"], "WGBI 편입"),
    ("bessent",   ["bessent","베센트","베선트"],                              "베센트 재무장관"),
    ("trump",     ["trump","트럼프"],                                         "트럼프"),
    ("tariff",    ["tariff","관세","trade war","무역전쟁"],                   "관세/무역"),
    ("powell",    ["powell","파월"],                                          "파월 발언"),
    ("fed",       ["federal reserve","fomc","연준","금통위",
                   "rate hike","rate cut","rate decision","interest rate",
                   "fed rate","fed votes","fed raises","fed cuts","fed holds",
                   "rate unchanged","fed decision","fed-hike","hike bets",
                   "kashkari","daly","waller","barkin","bostic","cook","kugler",
                   "jefferson","williams","mester","logan","collins","hammack",
                   "fed chair","fed governor","fed president","fed official",
                   "monetary policy","통화정책","금리 인하 신중","금리 동결"],  "Fed/연준"),
    ("auction",   ["auction","입찰","국채 발행"],                             "국채 입찰"),
    ("bond_demand",["buying treasur","buying bond","buying us bond",
                    "blackrock","pimco","vanguard","buying debt",
                    "strong auction","treasury rally","bond rally",
                    "국채 매수","채권 매수","강세 마감","수요 강세"],          "국채 매수세"),
    ("cpi",       ["cpi","consumer price","pce","inflation data","inflation report",
                   "inflation figures","inflation slows","inflation rises","inflation falls",
                   "inflation cools","inflation jumps","inflation eases","inflation hits",
                   "인플레","물가 지수","물가 상승률","물가 발표","소비자물가"],    "물가/CPI"),
    ("jobs",      ["payroll","nonfarm","employment","labor market","labor report",
                   "job market","jobs report","jobs data","job gains","job losses",
                   "고용","실업","노동"],                                       "고용지표"),
    ("gdp",       ["gdp","recession","경기침체","성장률"],                    "경제성장"),
    ("ism",       ["ism manufacturing","ism services","ism index",
                   "manufacturing pmi","services pmi","pmi"],                "ISM/PMI"),
    ("election",  ["election","midterm","vote","primary","ballot",
                   "선거","중간선거","대선","총선"],                           "선거/정치"),
    ("oil",       ["crude oil","wti","brent","유가","oil price",
                   "opec","iran","oil supply","oil demand"],                  "유가/원자재"),
    ("kr_close",  ["국고채 금리","국채선물","국채 금리","채권 시장 마감",
                   "채권 강세","채권 약세","국고채 상승","국고채 하락"],       "국내채권"),
]

# 후속/평가 기사 감지 키워드 — 과거 이벤트의 사후 평가 보도임을 판별
_FOLLOWUP_KW_EN = ["success", "successful", "hails", "praised", "praises",
                   "fails to", "disappoints", "failed", "reaction to", "aftermath"]
_FOLLOWUP_KW_KO = ["성공", "평가", "결과", "반응", "효과"]

def _is_followup(title: str, lang: str) -> bool:
    t = title.lower()
    kws = _FOLLOWUP_KW_KO if lang == "ko" else _FOLLOWUP_KW_EN
    return any(k in t for k in kws)

def _title_to_market_ctx(title: str, cat: str) -> str:
    """기사 제목을 분석해 구체적·명확한 시장 영향 설명 생성"""
    import re as _re
    t = title.lower()

    ease  = any(w in t for w in ["cut","lower","reduc","ease","pause","halt","truce",
                                  "agree","deal","resolv","calm","stabiliz","인하","완화","합의"])
    tight = any(w in t for w in ["rais","hike","increas","impos","expand","surge","spike",
                                  "threat","war","인상","부과","강화","확대"])

    dm = _re.search(r'\$\s*(\d+(?:\.\d+)?)\s*(trillion|billion|million)', t)
    dollar_str = ""
    if dm:
        v = float(dm.group(1))
        u = {"trillion": "조", "billion": "억", "million": "백만"}[dm.group(2)]
        dollar_str = f" {v:.0f}{u} 달러"

    bpm = _re.search(r'(\d+)\s*(?:basis points?|bps?)', t)
    bp_str = f" {bpm.group(1)}bp" if bpm else ""

    # % 수치 추출 (예: "3.4%", "2.6%")
    pct_m = _re.search(r'(\d+\.?\d*)\s*%', t)
    pct_str = f" {pct_m.group(1)}%" if pct_m else ""

    if cat in ("tariff", "trump"):
        if ease and not tight:
            return "미·중 관세 협상 완화 — 수입물가 상승 우려 감소, 미국 국채 시장금리 하락↓ 요인."
        elif tight and not ease:
            return "미국 관세 강화·무역 갈등 — 수입물가 상승으로 인플레이션 기대 자극, 미국 국채 시장금리 상승↑ 압력."
        elif "summit" in t or "meeting" in t:
            return "미·중 정상회담 — 협상 결과에 따라 관세·인플레이션 기대 및 미국 국채 시장금리 방향 결정."
        else:
            return "트럼프 무역·재정 정책 — 재정적자 확대 시 미 국채 공급 증가, 장기 시장금리 상승↑ 압력."

    elif cat == "fed":
        # 과거형/부정 먼저 체크 — "after latest rate hike", "may not have to hike", "no more hike" 등은
        # 새로운 인상 결정이 아니라 과거 언급이므로 인상 결정으로 오판하지 않음
        past_hike = any(p in t for p in ["after latest","after the hike","after rate hike","after recent",
                                          "after last","following the hike","following rate"])
        neg_hike  = any(p in t for p in ["not have to hike","no more hike","no hike","won't hike",
                                          "not hike","not raise","may not","need not","needn't",
                                          "don't need to","doesn't need"])

        if not past_hike and not neg_hike and any(w in t for w in [
                "hike","raises rate","raised rate","votes to raise","voted to raise",
                "rate increase","rate increases","rate rises","more increase","more hikes",
                "additional hike","additional increase","further hike","further increase",
                "two more","need to raise","needs to raise","should raise","must raise"]):
            return f"연준(Fed) 기준금리 인상{bp_str} 결정·인상 필요 발언 — 긴축 경로 지속 시사, 단기물(2년) 시장금리 상승↑ 압력."
        elif not past_hike and not neg_hike and any(w in t for w in ["cuts rate","cut rate",
                                                                       "votes to cut","voted to cut",
                                                                       "lower","reduc","decreas"]):
            return f"연준(Fed) 기준금리 인하{bp_str} 결정 — 미국 국채 단기물(2년) 시장금리 하락↓, 완화 사이클 본격화."
        elif any(w in t for w in ["pause","hold","unchanged","maintain","wait-and-see","wait and see","관망"]):
            return "연준(Fed) 기준금리 동결·관망 — 추가 인상·인하 모두 신중, 향후 경제 지표 의존 기조."
        elif neg_hike or any(w in t for w in ["may not","not need","no need","no reason to hike"]):
            return "연준(Fed) 위원 추가 인상 불필요 발언 — 기준금리 인상 종료 시사, 미국 국채 시장금리 하락↓ 요인."
        elif any(w in t for w in ["cautious","patient","gradual","no rush","not yet",
                                   "still high","too high","no hurry","신중","점진적","서두르지",
                                   "overheating","on watch","watch for","weigh rate","weigh interest",
                                   "data-depend","data depend","assess","monitoring","looming",
                                   "hike bets","hike-bets","fed-hike","rate path","rate hike path",
                                   "labor market","strong labor","tight labor"]):
            return "연준(Fed) 위원 금리 인하 신중 발언 — 물가·수요 과열 모니터링 중, 기준금리 인하 속도 조절 시사. 미국 국채 시장금리 상방↑ 압력."
        elif any(w in t for w in ["hawkish","매파","aggressive","더 오래","higher for longer"]):
            return "연준(Fed) 위원 매파 발언 — 고금리 장기화 시사, 미국 국채 시장금리 상승↑ 압력."
        elif any(w in t for w in ["dovish","비둘기","soon","near","임박","인하 기대","cut soon","cut next"]):
            return "연준(Fed) 위원 완화적 발언 — 기준금리 인하 기대 강화, 미국 국채 시장금리 하락↓ 요인."
        else:
            return ""

    elif cat == "warsh":
        if ("debt cost" in t or "managing" in t) and ("not inflation" in t or "inflation" not in t[:80]):
            return "워시 Fed 의장 — 연준이 인플레보다 국채 이자비용 관리에 집중 발언. 금리 GDP 성장률 초과 위험 경고, 장기금리 상승↑ 압력."
        elif "gdp" in t and any(w in t for w in ["top","exceed","threat","surpass","over","soon"]):
            return "워시 Fed 의장 — 금리가 GDP 성장률 초과 위협 경고. 재정 지속가능성 우려로 장기금리 상승↑."
        elif any(w in t for w in ["hike","hawkish","매파","more hike","추가 인상","aggressive","higher for longer"]):
            return "워시 Fed 의장 매파 발언 — 기준금리 추가 인상 또는 고금리 장기화 시사, 국채 시장금리 상승↑."
        elif any(w in t for w in ["cut","dovish","비둘기","인하","slow"]):
            return "워시 Fed 의장 완화 신호 — 기준금리 인하 기대 강화, 국채 시장금리 하락↓ 요인."
        else:
            return ""

    elif cat == "cpi":
        # "rises...below expectations" 오판 방지: 복합구 먼저 체크
        miss = any(p in t for p in ["below expect","below forecast","below est","miss",
                                     "soften","softer","soft","cool","eases","slows",
                                     "예상 하회","예상보다 낮","하회"])
        beat = any(p in t for p in ["above expect","above forecast","above est","beat",
                                     "hotter","exceed","예상 상회","예상보다 높","상회"])
        # 어떤 물가 지표인지 특정
        idx = "PCE(개인소비지출)" if "pce" in t else ("CPI(소비자물가)" if "cpi" in t else "미국 물가")
        if miss and not beat:
            return f"미국 {idx}{pct_str} 예상 하회 — 연준 기준금리 추가 인하 기대 강화, 미국 국채 시장금리 하락↓ 요인."
        elif beat and not miss:
            return f"미국 {idx}{pct_str} 예상 상회 — 연준 기준금리 인하 기대 후퇴, 미국 국채 시장금리 상승↑ 압력."
        elif any(w in t for w in ["fall","drop","cool","ease","slow","low","declin","soften"]):
            return f"미국 {idx}{pct_str} 둔화 — 연준 기준금리 인하 기대 강화, 미국 국채 시장금리 하락↓ 요인."
        elif any(w in t for w in ["rise","up","high","hot","surge","jump"]):
            return f"미국 {idx}{pct_str} 상승 — 연준 기준금리 인하 기대 후퇴, 미국 국채 시장금리 상승↑ 압력."
        else:
            return ""  # 원제목 그대로 표시

    elif cat == "bond_demand":
        if any(w in t for w in ["blackrock","pimco","vanguard","institutional","fund","hedge"]):
            who = "블랙록" if "blackrock" in t else ("핌코" if "pimco" in t else ("뱅가드" if "vanguard" in t else "기관"))
            return (f"{who} 등 기관투자자의 강한 미국 국채 매수 수요 — "
                    f"CPI·Fed 이슈로 금리가 급등한 후 저가 매수세 유입, 미국 국채 시장금리 상승분 반납·하락↓ 마감.")
        elif any(w in t for w in ["rally","강세","매수","buying"]):
            return "미국 국채 강한 매수세 유입 — 금리 급등 후 저가 매수 또는 안전자산 수요로 시장금리 하락↓ 마감."
        else:
            return "미국 국채 수요 동향 — 기관 매수 강도가 금리 방향 결정."

    elif cat == "auction":
        is_kr_auction = any(w in t for w in ["국고채","서울채권","한국 국채","국내 채권"])
        if is_kr_auction:
            if any(w in t for w in ["강하","호조","강세","견조","상승"]):
                return "국내채권 입찰 호조 — 강한 국고채 수요 확인, 국내 시장금리 하락↓ 요인."
            elif any(w in t for w in ["부진","약세","약하","하락"]):
                return "국내채권 입찰 부진 — 국고채 수요 약화, 국내 시장금리 상승↑ 압력."
            else:
                return ""
        # 입찰 예정(looms/ahead/upcoming) 기사는 결과 없음 → 분석 불가
        if any(w in t for w in ["looms","loom","upcoming","ahead","this week","scheduled",
                                  "coming up","awaits","awaiting","anticipat","set for",
                                  "gauntlet","tread water","tread-water"]):
            return ""
        if any(w in t for w in ["weak","poor","tail","disappoint","miss","soft"]):
            return "미국 국채 입찰 부진 — 낙찰금리 상승(테일 발생), 미국 국채 시장금리 상승↑."
        elif any(w in t for w in ["strong","solid","robust","demand","well"]):
            return "미국 국채 입찰 호조 — 강한 수요(높은 bid-to-cover), 미국 국채 시장금리 하락↓ 요인."
        else:
            return ""

    elif cat == "jobs":
        if any(w in t for w in ["strong","beat","surge","rise","robust","add","jump"]):
            return "미국 고용지표 강세 — 경기 과열 우려로 연준 기준금리 인하 명분 약화, 미국 국채 시장금리 상승↑."
        elif any(w in t for w in ["weak","fall","miss","slow","decline","lose","soft"]):
            return "미국 고용지표 부진 — 경기 둔화 우려로 연준 기준금리 인하 기대 강화, 미국 국채 시장금리 하락↓."
        else:
            return ""

    elif cat == "gdp":
        if any(w in t for w in ["recession","contraction","negative","shrink","weak"]):
            return "미국 경기 침체 우려 — 안전자산 선호로 미국 국채 매수 증가, 시장금리 하락↓."
        elif any(w in t for w in ["growth","beat","strong","expand","robust"]):
            return "미국 경제 성장 호조 — 채권 수요 약화, 미국 국채 시장금리 상승↑ 가능."
        else:
            return ""

    elif cat == "ism":
        if any(w in t for w in ["above","beat","strong","expand","above expect","상회"]):
            return "ISM 지수 예상 상회 — 제조업·서비스 경기 확장세 확인, 경기 강세로 채권 약세 요인."
        elif any(w in t for w in ["below","miss","contraction","below expect","하회","위축"]):
            return "ISM 지수 예상 하회 — 경기 둔화 신호, 채권 강세(금리 하락) 요인."
        else:
            return ""

    elif cat == "election":
        if "midterm" in t or "중간선거" in t:
            el_type = "미국 중간선거"
        elif "presidential" in t or "대선" in t:
            el_type = "미국 대선"
        else:
            el_type = "미국 선거"
        # 금리 방향이 제목에 직접 있으면 추출
        yield_up   = any(w in t for w in ["yields rise","yield rise","rates rise","rate rise",
                                           "yields higher","yields climb","yields jump","금리 상승","금리 올라"])
        yield_down = any(w in t for w in ["yields fall","yield fall","rates fall","rate fall",
                                           "yields lower","yields drop","금리 하락","금리 내려"])
        yield_note = " 실제 미 국채 금리 상승↑." if yield_up else (" 실제 미 국채 금리 하락↓." if yield_down else "")
        if any(w in t for w in ["republican","공화","red wave","gop","red sweep"]):
            return (f"{el_type} — 공화당 강세, 감세·재정 확대 기대 → "
                    f"국채 공급 증가 우려, 장기금리 상승↑ 압력.{yield_note}")
        elif any(w in t for w in ["democrat","민주","blue wave","blue sweep"]):
            return f"{el_type} — 민주당 강세, 재정 긴축 기대 → 국채 공급 우려 완화, 장기금리 하락↓ 요인.{yield_note}"
        elif any(w in t for w in ["await","result","결과","불확실","uncertain"]):
            return (f"{el_type} — 결과 불확실성에 금리 변동."
                    f" 공화당 집권 시 감세·재정 확대 → 국채 공급 증가 → 장기금리 상승↑ 예상.{yield_note}")
        else:
            return (f"{el_type} — 재정 정책 방향 주목."
                    f" 공화당 집권 시 감세·재정 확대 → 국채 공급 증가 → 장기금리 상승↑ 압력.{yield_note}")

    elif cat == "oil":
        if any(w in t for w in ["drop","fall","decline","crash","급락","하락","급등하락"]):
            return "유가 하락 — 인플레 압력 완화 기대, 채권 강세(금리 하락↓) 요인."
        elif any(w in t for w in ["rise","surge","jump","spike","급등","상승"]):
            return "유가 상승 — 인플레 우려 재부각, 채권 약세(금리 상승↑) 압력."
        else:
            return ""

    _fallback = {
        "buyback":  "미국 재무부 국채 바이백 — 장기물 공급 축소 효과, 미국 국채 장기 시장금리 하락↓ 요인.",
        "bessent":  "베센트 미국 재무장관 발언 — 국채 발행·만기 구조 결정권자, 장기물 방향 주목.",
        "wgbi":     "",  # 한국어 원제목이 더 정확 → ctx 없이 원제목 표시
        "kr_close": "",
        "powell":   "파월 연준 전 의장 발언 — 통화정책 방향 참고 신호.",
    }
    return _fallback.get(cat, "")

# 이벤트별 시장 영향 설명
_EVENT_IMPACT = {
    "buyback":  "재무부가 시장에서 국채를 직접 매입 → 단기적으로 공급 축소 효과, 금리 하락↓ 요인. "
                "특히 장기물(20Y·30Y) 중심 매입 시 장기금리 하락 기대. 한전채 등 공기업채 발행 조건 개선 가능.",
    "warsh":    "케빈 워시는 대표적 매파(hawkish) 인사로 금리 인하에 극히 신중한 입장. "
                "Fed 의장·고위직 지명 가능성 거론 시 '더 높고 더 오래(higher for longer)' 기대 → 금리 상승↑ 압력.",
    "bessent":  "베센트 재무장관은 국채 발행 계획·바이백·만기 구조를 직접 결정. "
                "장기물 발행 억제 시사 → 금리 하락↓, 장기물 확대 시사 → 금리 상승↑ 요인.",
    "trump":    "트럼프 재정 확대·감세 정책은 국채 공급 증가 → 장기금리 상승↑ 압력. "
                "관세 인상 동반 시 인플레 우려로 금리 추가 상방 가능.",
    "tariff":   "관세는 수입물가 상승 → 인플레이션 기대 상승 → 금리 상방↑ 압력. "
                "단, 경기 둔화 우려 동반 시 안전자산 수요로 금리 하락↓ 혼재.",
    "powell":   "파월 발언은 금리 방향의 핵심 신호. 매파적 → 금리 상승↑, 비둘기파적 → 금리 하락↓. "
                "'금리 인하 시기' 및 '인플레 목표 달성' 표현에 주목.",
    "fed":      "연준 스탠스는 단기금리(2Y) 주도. 금리 인하 기대 후퇴 시 "
                "단기물 중심 금리 상승↑, 장단기 스프레드 플래트닝 진행.",
    "bond_demand": "CPI·Fed 이슈 등으로 미국 국채 시장금리가 급등한 후, 기관투자자(블랙록 등)의 저가 매수세 유입 → "
                   "금리 상승분 일부 반납, 하락↓ 마감. '물가 충격에도 결국 국채가 피난처'라는 시장 판단 반영.",
    "auction":  "미 국채 입찰 수요 부진(낮은 bid-to-cover, 테일 발생) → 금리 상승↑. "
                "강한 수요(외국인·연기금) → 금리 하락↓. 한국 시간 새벽에 결과 발표.",
    "cpi":      "물가 예상 상회 → 금리 인하 기대 후퇴 → 금리 상승↑. "
                "예상 하회 → 인하 기대 강화 → 금리 하락↓. 국내 채권시장 동조화 강함.",
    "jobs":     "강한 고용 → 경기 과열·인하 명분 약화 → 금리 상승↑. "
                "약한 고용 → 경기 둔화 우려·인하 기대 → 금리 하락↓.",
    "gdp":      "경기 둔화 → 안전자산 선호·채권 매수 → 금리 하락↓. "
                "단, 인플레 동반 시 스태그플레이션 우려로 금리 상승↑ 전환 가능.",
    "wgbi":     "한국이 WGBI(세계국채지수)에 편입되어 글로벌 패시브 자금의 국채 매수 유입 기대. "
                "외국인 장기 수요 증가 → 금리 하락↓ 압력 지속. 한전채 등 공기업채 스프레드 축소 가능.",
    "kr_close": "전일 국내 채권시장 마감 — 실제 금리 움직임을 직접 반영한 시장 결과. "
                "발행 계획·WGBI·환율 등 복합 요인이 맞물려 금리 방향성 결정.",
}

# 이벤트별 모순 설명 — 예상 하락 요인인데 실제 미국 국채 시장금리 상승한 경우
_EVENT_CONTRADICT_DOWN_UP = {
    "buyback":  "다만 실제 미국 국채 시장금리는 오히려 상승 — 바이백 물량이 시장 기대에 못 미쳤거나 단기물 중심 구성으로 장기물 수급 개선 효과 제한.",
    "gdp":      "다만 실제 미국 국채 시장금리는 오히려 상승 — 경기 둔화보다 인플레이션 우려가 더 강하게 반영된 것으로 해석.",
    "jobs":     "다만 실제 미국 국채 시장금리는 오히려 상승 — 헤드라인 부진에도 임금 상승률·노동 참가율 등이 인플레이션 우려를 자극.",
    "cpi":      "다만 실제 미국 국채 시장금리는 오히려 상승 — 헤드라인 하회에도 서비스 물가 등 근원 항목이 예상보다 강하게 나온 것으로 해석.",
}

# 이벤트별 모순 설명 — 예상 상승 요인인데 실제 미국 국채 시장금리 하락한 경우
_EVENT_CONTRADICT_UP_DOWN = {
    "warsh":    "다만 실제 미국 국채 시장금리는 오히려 하락 — 매파 발언이 기존 시장 기대 범위 안이라 안도 매수 유입.",
    "trump":    "다만 실제 미국 국채 시장금리는 오히려 하락 — 정책 실제 집행 불확실성 속 경기 둔화 우려가 앞서 안전자산 수요 증가.",
    "tariff":   "다만 실제 미국 국채 시장금리는 오히려 하락 — 관세 충격으로 인한 경기 침체 우려가 인플레이션 공포를 압도, 안전자산인 국채 매수 우위.",
    "powell":   "다만 실제 미국 국채 시장금리는 오히려 하락 — 비둘기파적 신호가 예상보다 강하게 전달되며 기준금리 인하 기대 강화.",
    "auction":  "다만 실제 미국 국채 시장금리는 오히려 하락 — 입찰 수요가 예상을 상회하며 낙찰금리 하락.",
}

# 이벤트별 비판적 시각 / 반대 해석
_EVENT_CRITICAL = {
    "buyback":  "비판적 시각: 바이백 규모가 실질적 수급 개선에 미흡하다는 지적. "
                "재정적자 심화 속 단순 만기 교환에 그칠 경우 장기금리 상승↑ 전환 가능. "
                "시장 신뢰성 논란 시 역효과 우려.",
    "warsh":    "반론: 과도한 긴축은 경기 침체를 앞당겨 결국 급격한 금리 인하로 이어질 수 있다는 주장. "
                "시장은 매파 발언에도 인하 기대를 유지하는 경향.",
    "bessent":  "반론: 장기물 발행 억제는 단기적 호재이나 이후 장기물 공급 집중 우려를 키울 수 있음. "
                "정치적 목적의 금리 개입이라는 비판도 존재.",
    "trump":    "반론: 관세·감세 정책이 실제 집행되지 않을 경우(의회 협상) 금리 영향 제한적. "
                "정치적 발언과 실제 정책 간 괴리가 큰 사례 다수.",
    "tariff":   "반론: 관세가 오히려 수요를 위축시켜 경기 둔화 → 금리 인하 압력으로 이어질 수도. "
                "인플레와 침체 동시 우려(스태그플레이션) 시 채권 방향 불확실.",
    "powell":   "반론: 파월 발언이 시장 기대와 다를 경우 단기 변동성만 유발하고 방향성은 데이터에 수렴. "
                "연설 전후 금리 되돌림 현상 빈번.",
    "fed":      "반론: 연준 내 의견 분화(매파/비둘기파 혼재) 시 시장에 혼선 가능. "
                "점도표(dot plot)와 실제 정책 괴리가 종종 발생.",
    "auction":  "주의: 입찰 직전 금리 상승 후 낙찰 시 금리 하락 패턴(cycle) 반복되는 경향. "
                "단순 수급보다 수급 이후의 딜러 포지션 해소 흐름이 더 중요.",
    "cpi":      "주의: CPI 발표 직후 변동성이 크지만 수 시간 내 반등·되돌림 빈번. "
                "시장의 선반영(priced-in) 여부 확인 필요.",
    "jobs":     "주의: 고용지표는 후행성이 강해 실제 경기를 늦게 반영. "
                "임시직·시간제 증가 등 고용의 질 저하 시 강한 수치도 해석 유의.",
    "gdp":      "반론: GDP 초기 발표치는 수정 폭이 크고 시장 반응이 단기적. "
                "시장은 GDP보다 고용·물가의 선행 지표를 더 중시하는 경향.",
}


def _parse_rss_title(raw):
    """RSS 제목에서 HTML 태그 제거 후 '기사제목 - 출처' 분리"""
    raw = re.sub(r'<[^>]+>', '', raw).strip()
    m = re.match(r'^(.*?)\s+-\s+([^-]+)$', raw)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return raw, ""


def _ticks_to_bp(ticks_str):
    """'10년물 26틱↓' → '약 3.1bp'  (KTB 선물 1틱=0.01, DV01 기준 환산)"""
    m = re.match(r'(\d+)년물\s+(\d+)틱(↑|↓)', ticks_str)
    if not m:
        return ""
    tenor = int(m.group(1))
    ticks = int(m.group(2))
    # DV01: 10년물 ≈ 80,000원/bp → 1tick(10,000원) ≈ 0.12bp
    #        3년물 ≈ 28,000원/bp → 1tick(10,000원) ≈ 0.36bp
    if tenor >= 10:
        bp_per_tick = 0.12
    elif tenor >= 5:
        bp_per_tick = 0.20
    else:
        bp_per_tick = 0.36
    return f"약 {round(ticks * bp_per_tick, 1)}bp"


def fetch_oil_price() -> dict:
    """WTI 현물 유가 (CL=F) 직전 종가·등락 반환"""
    try:
        import yfinance as yf
        hist = yf.Ticker("CL=F").history(period="5d")
        if len(hist) < 2:
            return {}
        curr = round(float(hist["Close"].iloc[-1]), 2)
        prev = round(float(hist["Close"].iloc[-2]), 2)
        chg  = round(curr - prev, 2)
        return {"price": curr, "chg": chg}
    except Exception:
        return {}


def _parse_infomax_article(article_url: str) -> dict:
    """연합인포맥스 기사 본문에서 미국 금리·유가·배경 수치 추출.
    반환: {"us_2y": float, "us_10y": float, "wti": float, "summary": str}
    """
    result = {}
    try:
        from bs4 import BeautifulSoup
        resp = requests.get(article_url, timeout=10,
                            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
        soup = BeautifulSoup(resp.text, "html.parser")
        # 인포맥스 본문 선택자
        body = (soup.select_one(".article-txt") or
                soup.select_one(".view_text") or
                soup.select_one("#articleBody") or
                soup.select_one(".news_view"))
        if not body:
            return result
        text = body.get_text(" ", strip=True)

        # 미국 2년물 금리 (예: "2년물 4.74%", "2-year 4.74%")
        m2 = re.search(r'(?:2년물|2-year|2Y)[^0-9]*(\d+\.\d+)%', text)
        if m2: result["us_2y"] = float(m2.group(1))

        # 미국 10년물 금리
        m10 = re.search(r'(?:10년물|10-year|10Y)[^0-9]*(\d+\.\d+)%', text)
        if m10: result["us_10y"] = float(m10.group(1))

        # WTI 유가
        mwti = re.search(r'WTI[^0-9]*(\d+\.\d+)', text)
        if mwti: result["wti"] = float(mwti.group(1))

        # 미국 금리 변화 방향 (배경 요약용)
        if text:
            result["body_text"] = text[:800]

    except Exception as e:
        print(f"  인포맥스 본문 파싱 오류: {e}")
    return result


def fetch_night_futures():
    """연합인포맥스 국채선물 야간 마감 기사 수집. 오늘 기사만 사용(24시간 이내).
    반환: {"headline": str, "ticks": str, "direction": "up"/"down"/"flat",
           "driver": str, "article": dict} 또는 {}
    """
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from datetime import timezone
    UA  = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0"
    url = ("https://news.google.com/rss/search"
           "?q=국채선물+야간+인포맥스&hl=ko&gl=KR&ceid=KR:ko")
    print("[ 야간선물 마감 기사 수집 ]")
    now_utc = datetime.utcnow().replace(tzinfo=timezone.utc)
    try:
        r    = requests.get(url, timeout=12, headers={"User-Agent": UA})
        root = ET.fromstring(r.content)
        candidates = []
        for it in root.findall(".//item")[:15]:
            raw    = re.sub(r'<[^>]+>', '', it.findtext("title", "").strip())
            m      = re.match(r'^(.*?)\s+-\s+([^-]+)$', raw)
            title  = m.group(1).strip() if m else raw
            source = m.group(2).strip() if m else ""
            pub    = it.findtext("pubDate", "")
            link   = it.findtext("link", "") or it.findtext("guid", "")
            if "국채선물" not in title:
                continue
            if not ("einfomax" in source.lower() or "인포맥스" in source
                    or "연합" in source or "yonhap" in source.lower()
                    or "kb" in source.lower() or "서울경제" in source):
                continue
            try:
                dt = parsedate_to_datetime(pub) if pub else None
            except Exception:
                dt = None
            if dt and (now_utc - dt).total_seconds() > 36 * 3600:
                print(f"  건너뜀(오래됨): {title[:50]} ({pub})")
                continue
            candidates.append((dt, title, link))

        if not candidates:
            print("  → 오늘 야간선물 기사 없음")
            return {}

        candidates.sort(key=lambda x: x[0] if x[0] else 0, reverse=True)
        _, headline, article_url = candidates[0]

        # 틱수·방향 파싱
        tick_m    = re.search(r'(\d+년물)\s+(\d+틱)(↑|↓)', headline)
        ticks     = ""
        direction = "flat"
        if tick_m:
            ticks     = f"{tick_m.group(1)} {tick_m.group(2)}{tick_m.group(3)}"
            direction = "up" if tick_m.group(3) == "↑" else "down"

        # 이유 파싱
        driver_m = re.match(r'국채선물,\s*(.+?)(?:…|\.\.\.)', headline)
        driver   = driver_m.group(1).strip() if driver_m else ""

        # 기사 본문 파싱 (인포맥스 URL인 경우)
        article_data = {}
        if article_url and ("einfomax" in article_url or "yna.co.kr" in article_url):
            article_data = _parse_infomax_article(article_url)
            if article_data.get("us_2y"):
                print(f"  본문 파싱 성공: 2Y={article_data.get('us_2y')} 10Y={article_data.get('us_10y')} WTI={article_data.get('wti')}")

        print(f"  → {headline[:70]}")
        return {"headline": headline, "ticks": ticks, "direction": direction,
                "driver": driver, "article": article_data}
    except Exception as e:
        print(f"  야간선물 기사 오류: {e}")
        return {}


def fetch_bond_news_all():
    """채권/금리 관련 헤드라인 수집. 48시간 이내 기사만 반환: list of (title, source, lang)"""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from datetime import timezone
    UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0"
    print("[ 금융시장 뉴스 수집 ]")
    now_utc = datetime.utcnow().replace(tzinfo=timezone.utc)
    items = []
    # 월요일은 금요일 미국장 커버 위해 72시간, 나머지는 48시간 (전일 기사 포함)
    _news_hours = 72 if datetime.utcnow().weekday() == 0 else 48

    def _is_fresh(pub_str, max_hours=None):
        """pubDate 문자열이 max_hours 이내면 True (한국 장 마감~익일 개장 창)"""
        if max_hours is None:
            max_hours = _news_hours
        if not pub_str:
            return True  # 날짜 없으면 일단 포함
        try:
            dt = parsedate_to_datetime(pub_str)
            return (now_utc - dt).total_seconds() < max_hours * 3600
        except Exception:
            return True

    # ── 영문 소스 (CNBC, MarketWatch, Google News EN) ──────────────────
    en_sources = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
        "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines",
        "https://news.google.com/rss/search?q=US+Treasury+yield+Fed+bond+buyback&hl=en&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=Federal+Reserve+interest+rate+cautious+FOMC&hl=en&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=Fed+rate+hike+cut+hold+2026&hl=en&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=US+CPI+inflation+consumer+price+index+Treasury&hl=en&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=Treasury+yield+reaction+CPI+buying+bonds&hl=en&gl=US&ceid=US:en",
    ]
    # 핵심 채권/금리 키워드: 하나라도 있으면 통과
    en_kw_core = ["treasury","yield","bond","fed","federal reserve","fomc","powell","warsh",
                  "inflation","pce","cpi","consumer price","buyback","auction","rate hike",
                  "rate cut","interest rate","basis point","10-year","2-year","30-year",
                  "debt ceiling","fiscal deficit","quantitative"]
    # 맥락 키워드: 핵심 키워드와 함께 있을 때만 통과
    en_kw_ctx  = ["tariff","trump","gdp","jobs report","nonfarm","ism","recession","oil","wti","crude"]
    # 제외 키워드: 이게 있으면 무조건 제외
    en_kw_excl = ["startup","health benefit","silver price","xag/usd","gold price","xau/usd",
                  "crypto","bitcoin","ethereum","nft","real estate","mortgage application"]

    def _en_relevant(t):
        tl = t.lower()
        if any(x in tl for x in en_kw_excl):
            return False
        if any(x in tl for x in en_kw_core):
            return True
        # 맥락 키워드만 있는 경우: "trump tariff" + 10년물 언급 같이 있어야
        if any(x in tl for x in en_kw_ctx):
            return any(x in tl for x in ["treasury","yield","bond","rate","fomc"])
        return False
    import html as _html_mod
    import re as _re

    def _clean_desc(raw: str) -> str:
        """RSS description에서 HTML 태그 제거 후 200자로 자르기"""
        if not raw:
            return ""
        txt = _re.sub(r'<[^>]+>', ' ', raw)
        txt = _html_mod.unescape(txt)
        txt = _re.sub(r'\s+', ' ', txt).strip()
        return txt[:220]

    for url in en_sources:
        try:
            resp = requests.get(url, timeout=12, headers={"User-Agent": UA})
            root = ET.fromstring(resp.content)
            cnt = 0
            for it in root.findall(".//item")[:25]:
                pub = it.findtext("pubDate", "")
                if not _is_fresh(pub):
                    continue
                title, source = _parse_rss_title(it.findtext("title","").strip())
                desc = _clean_desc(it.findtext("description",""))
                if _en_relevant(title) and title not in [x[0] for x in items]:
                    items.append((title, source, "en", desc))
                    cnt += 1
                    if cnt >= 4:
                        break
        except Exception as e:
            print(f"  영문 뉴스 오류: {e}")

    # ── 한국어 소스 (Google News KR) ──────────────────────────────────
    ko_sources = [
        ("https://news.google.com/rss/search?q=미국+국채+연준+바이백+워시+트럼프&hl=ko&gl=KR&ceid=KR:ko",
         ["국채","연준","금리","바이백","채권","트럼프","워시","관세"]),
        ("https://news.google.com/rss/search?q=인포맥스+채권+자금시장+국고채&hl=ko&gl=KR&ceid=KR:ko",
         ["채권","금리","국고채","자금시장","한전채","기준금리","스프레드"]),
        ("https://news.google.com/rss/search?q=국고채+채권+금리+한국은행+금통위&hl=ko&gl=KR&ceid=KR:ko",
         ["채권","금리","국고채","자금시장","기준금리","금통위","크레딧"]),
    ]
    for url, kw in ko_sources:
        try:
            resp = requests.get(url, timeout=12, headers={"User-Agent": UA})
            root = ET.fromstring(resp.content)
            cnt = 0
            for it in root.findall(".//item")[:25]:
                pub = it.findtext("pubDate", "")
                if not _is_fresh(pub):
                    continue
                title, source = _parse_rss_title(it.findtext("title","").strip())
                desc = _clean_desc(it.findtext("description",""))
                if any(k in title for k in kw) and title not in [x[0] for x in items]:
                    items.append((title, source, "ko", desc))
                    cnt += 1
                    if cnt >= 3:
                        break
        except Exception as e:
            print(f"  국내 뉴스 오류: {e}")

    print(f"  → 총 {len(items)}개 헤드라인 수집 ({_news_hours}시간 이내)", flush=True)
    for t, s, lang, *_ in items[:6]:
        print(f"    [{lang}] {t[:65]} ({s})")
    return items


def _gemini_pick_model(api_key):
    """사용 가능한 Gemini generateContent 모델 목록 반환 (우선순위 정렬). 없으면 []."""
    try:
        r = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=15
        )
        if r.status_code != 200:
            print(f"  [Gemini] 모델목록 오류 {r.status_code}: {r.text[:200]}")
            return []
        all_models = r.json().get("models", [])
        candidates = [
            m["name"].split("/")[-1]
            for m in all_models
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]
        # 전체 목록 출력 (디버깅용)
        print(f"  [Gemini] generateContent 지원 모델 {len(candidates)}개: {', '.join(candidates[:15])}")

        # tts/image/preview 모델 제외 (generateContent 텍스트 미지원 or 불안정)
        candidates = [c for c in candidates
                      if not any(x in c for x in ["tts", "image", "preview"])]
        # lite → flash → pro 순 (lite가 텍스트 JSON 출력 가장 안정적)
        def _rank(name):
            if "lite" in name:  return 0
            if "flash" in name: return 1
            if "pro" in name:   return 2
            return 3
        candidates.sort(key=_rank)
        return candidates
    except Exception as e:
        print(f"  [Gemini] 모델목록 조회 예외: {e}")
        return []


def generate_ai_issues(headlines, rate_10, chg_10, oil_price=None, oil_chg=0):
    """Gemini API → 헤드라인 기반 한국어 채권시장 이슈 2·3 생성.
    반환: {"issue2": {"title": str, "desc": str}, "issue3": ...} 또는 {}"""
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        print("  [Gemini] GEMINI_API_KEY 없음 → 키워드 폴백")
        return {}

    model_queue = _gemini_pick_model(api_key)
    if not model_queue:
        return {}
    model = model_queue.pop(0)

    def _fmt_item(item):
        t, s, lang = item[0], item[1], item[2]
        desc = item[3] if len(item) > 3 else ""
        base = f"- [{s}] {t}"
        return f"{base}\n  {desc}" if desc else base

    # 미국 야간시장 분석 → 영문 뉴스만 사용 (한국 장 시간 기사 제외)
    en_headlines = [item for item in headlines if item[2] == "en"]
    headline_lines = [_fmt_item(item) for item in en_headlines[:12]]
    headline_text  = "\n".join(headline_lines) if headline_lines else "(헤드라인 없음)"

    rate_line = f"미 국채 10년물 {rate_10:.3f}%({chg_10:+.1f}bp)" if rate_10 else ""
    oil_line  = f"WTI ${oil_price:.1f}({oil_chg:+.1f}달러)" if oil_price else ""
    mkt_data  = " / ".join(x for x in [rate_line, oil_line] if x)

    prompt = f"""당신은 한국 금융사 채권 운용 담당자를 위한 미국 채권시장 분석가입니다.
아래 미국 뉴스 기사에서 어제 밤 미국 채권(국채) 금리에 직접 영향을 준 이슈만 2가지 골라 분석하세요.

[시장 데이터]
{mkt_data}

[미국 뉴스 기사 (최근 48시간, 제목+요약)]
{headline_text}

[응답 규칙]
1. 아래 JSON 형식으로만 응답 (다른 텍스트·마크다운 없이)
2. 한국어로 작성
3. title: 15자 이내 핵심 제목 (인물명 또는 이슈명 포함)
4. desc: 2문장. 반드시 위 기사에 나온 실명·기관명·수치 사용. 마지막 문장은 국채금리 방향으로 마무리
5. 미국 채권금리와 직접 관련 없는 기사(스타트업 자금난, 국내 증시 등)는 무조건 제외
6. 위 기사에 근거 없는 내용 절대 창작 금지. 근거 없으면 null

{{"issue2": {{"title": "...", "desc": "..."}}, "issue3": {{"title": "...", "desc": "..."}}}}"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 2048},
    }
    # 404 응답에서 "use models/X" 패턴으로 대체 모델명 추출
    def _extract_suggested(text):
        m2 = re.search(r'use models/(gemini[\w.\-]+)', text)
        return m2.group(1) if m2 else None

    import time as _time

    def _try_next_model():
        nonlocal model
        if model_queue:
            model = model_queue.pop(0)
            return True
        return False

    # 모델당 최대 2회 503 재시도, 실패 시 큐의 다음 모델로 이동
    model_503_count = 0
    for attempt in range(8):
        try:
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:generateContent?key={api_key}")
            resp = requests.post(url, json=payload, timeout=45)
            if resp.status_code == 404:
                suggested = _extract_suggested(resp.text)
                if suggested:
                    print(f"  [Gemini] {model} 사용 중단 → {suggested} 시도")
                    model_queue.insert(0, suggested)
                else:
                    print(f"  [Gemini] {model} 404: {resp.text[:200]}")
                if not _try_next_model():
                    break
                model_503_count = 0
                continue
            if resp.status_code == 503:
                model_503_count += 1
                if model_503_count >= 2:
                    print(f"  [Gemini] {model} 503 반복 → 다음 모델")
                    if not _try_next_model():
                        break
                    model_503_count = 0
                else:
                    print(f"  [Gemini] {model} 503 → 3초 후 재시도")
                    _time.sleep(3)
                continue
            if resp.status_code != 200:
                print(f"  [Gemini] {model} 오류 {resp.status_code}: {resp.text[:300]}")
                if not _try_next_model():
                    break
                continue
            resp_json = resp.json()
            # finishReason 로그 (MAX_TOKENS이면 잘린 것)
            finish = ""
            try:
                finish = resp_json["candidates"][0].get("finishReason", "")
            except Exception:
                pass
            raw_text = resp_json["candidates"][0]["content"]["parts"][0]["text"].strip()
            print(f"  [Gemini] {model} finishReason={finish} len={len(raw_text)}")
            print(f"  [Gemini] raw[0:300]: {raw_text[:300]}")
            result = None
            # 1) response_mime_type=application/json이면 raw_text가 바로 JSON
            try:
                result = json.loads(raw_text)
            except json.JSONDecodeError as e1:
                print(f"  [Gemini] 직접 파싱 실패: {e1}")
            # 2) markdown 코드블록 or 앞뒤 텍스트 제거 후 재시도
            if result is None:
                m2 = re.search(r'\{.*\}', raw_text, re.DOTALL)
                if m2:
                    try:
                        result = json.loads(m2.group())
                    except json.JSONDecodeError as e2:
                        print(f"  [Gemini] regex 파싱 실패: {e2}")
            # 3) 잘린 JSON 복구 (중괄호 개수 맞추기)
            if result is None:
                try:
                    start = raw_text.index('{')
                    fragment = raw_text[start:]
                    open_count = fragment.count('{') - fragment.count('}')
                    repaired = fragment + '}' * max(open_count, 0)
                    result = json.loads(repaired)
                    print(f"  [Gemini] 잘린 JSON 복구 성공")
                except Exception as e3:
                    print(f"  [Gemini] 복구 실패: {e3}")
            # 4) 개별 issue 키 추출 fallback
            if result is None:
                result = {}
                for key in ("issue2", "issue3"):
                    m_k = re.search(
                        r'"' + key + r'"\s*:\s*\{"title"\s*:\s*"([^"]+)"\s*,\s*"desc"\s*:\s*"([^"]+)"',
                        raw_text
                    )
                    if m_k:
                        result[key] = {"title": m_k.group(1), "desc": m_k.group(2)}
            if not result:
                print(f"  [Gemini] JSON 파싱 최종 실패")
                return {}
            print(f"  [Gemini] 이슈2: {(result.get('issue2') or {}).get('title','(null)')}")
            print(f"  [Gemini] 이슈3: {(result.get('issue3') or {}).get('title','(null)')}")
            return result
        except Exception as e:
            print(f"  [Gemini] {model} 예외: {e} → 다음 모델 시도")
            if not _try_next_model():
                break
            model_503_count = 0
    print(f"  [Gemini] 모든 모델 실패 → 키워드 폴백")
    return {}


def build_market_analysis(us_rates, all_headlines, kr_bond=None, night_futures=None, oil=None):
    """
    미국 국채 금리 + 이벤트 + 야간선물 → 임원 보고용 시장 분석

    표시 기준 (의미 있는 변동):
    - 미국 10Y 또는 2Y 변화 ≥ ±5bp
    - WTI 변화 ≥ ±$2
    - 야간선물 ≥ 10틱
    - CPI·고용·Fed 결정 등 주요 이벤트
    기준 미달 시: 수치만 표시, 이슈/전망 미표시
    """
    chg_10  = us_rates.get("10Y", {}).get("chg_bps", 0)
    chg_2   = us_rates.get("2Y",  {}).get("chg_bps", 0)
    rate_10 = us_rates.get("10Y", {}).get("rate", 0)
    rate_2  = us_rates.get("2Y",  {}).get("rate", 0)
    rate_30 = us_rates.get("30Y", {}).get("rate", 0)
    nf      = night_futures or {}
    oil_data = oil or {}
    oil_chg  = oil_data.get("chg", 0) or 0

    # 기사 본문에서 미국 금리 수치 보완 (yfinance 2Y 오류 대체)
    nf_article = nf.get("article", {})
    if nf_article.get("us_2y") and (not rate_2 or abs(nf_article["us_2y"] - rate_2) > 0.3):
        # 본문에서 추출한 2Y가 yfinance보다 0.3%이상 차이 → 본문 값이 더 정확
        art_2y = nf_article["us_2y"]
        chg_2  = round((art_2y - rate_2) * 100, 1) if rate_2 else 0  # 임시 delta
        rate_2 = art_2y
        us_rates = dict(us_rates)
        us_rates["2Y"] = {"rate": art_2y, "chg_bps": chg_2, "date": us_rates.get("10Y", {}).get("date","")}
        print(f"  2Y 보정: 본문 추출값 {art_2y}% 사용 (yfinance={chg_10}bp)")
    if nf_article.get("wti") and not oil_data.get("price"):
        oil_data = {"price": nf_article["wti"], "chg": 0}

    # ── 야간선물 파싱 ────────────────────────────────────────────────
    nf_direction = None
    nf_ticks_num = 0
    line_night   = ""
    if nf.get("headline"):
        ticks     = nf.get("ticks", "")
        direction = nf.get("direction", "flat")
        driver    = nf.get("driver", "")
        if direction in ("up", "down"):
            nf_direction = direction
        import re as _re2
        m = _re2.search(r'(\d+)틱', ticks)
        if m:
            nf_ticks_num = int(m.group(1))
        bp_str = _ticks_to_bp(ticks) if ticks else ""

        # 틱 방향 → 금리 논점으로 서술 (틱↑=선물가격↑=금리↓, 틱↓=금리↑)
        bp_display = bp_str if bp_str else "약 0.0bp"
        if direction == "up":
            line_night = f"야간 국채선물: {ticks} 상승으로 금리 하락({bp_display} 수준)."
        elif direction == "down":
            line_night = f"야간 국채선물: {ticks} 하락으로 금리 상승({bp_display} 수준)."
        else:
            line_night = f"야간 국채선물: {ticks if ticks else '보합'} — 금리 방향 미확인."
        if driver:
            line_night = line_night.rstrip(".") + f" ({driver}거래)"

    # ── 의미 있는 변동 판단 ──────────────────────────────────────────
    # 이벤트 감지 (한국어 우선)
    detected    = {}
    seen_titles = set()
    for cat, kws, label in _EVENT_KW:
        for item in all_headlines:
            title, source, lang = item[0], item[1], item[2]
            if (lang == "ko"
                    and any(kw.lower() in title.lower() for kw in kws)
                    and title not in seen_titles):
                seen_titles.add(title)
                detected[cat] = {"cat": cat, "label": label,
                                 "title": title, "source": source, "lang": "ko"}
                break
        if cat not in detected:
            for item in all_headlines:
                title, source, lang = item[0], item[1], item[2]
                if (lang == "en"
                        and any(kw.lower() in title.lower() for kw in kws)
                        and title not in seen_titles):
                    seen_titles.add(title)
                    detected[cat] = {"cat": cat, "label": label,
                                     "title": title, "source": source, "lang": "en"}
                    break

    # 주요 이벤트 카테고리 (단순 발언보다 실제 데이터·결정이 중요)
    _MAJOR_EVENT_CATS = {"cpi", "jobs", "gdp", "auction", "buyback", "wgbi", "bond_demand"}
    has_major_event = any(c in detected for c in _MAJOR_EVENT_CATS)

    sig_rate    = abs(chg_10) >= 5 or abs(chg_2) >= 5
    sig_oil     = abs(oil_chg) >= 2.0
    sig_futures = nf_ticks_num >= 10
    is_significant = sig_rate or sig_oil or sig_futures or has_major_event

    top_events = []
    _seen_ev_titles = set()
    for cat, _, _ in _EVENT_KW:
        if cat in detected and len(top_events) < 3:
            ev_title = detected[cat].get("title", "")
            if ev_title not in _seen_ev_titles:  # 같은 기사 중복 표시 방지
                top_events.append(detected[cat])
                _seen_ev_titles.add(ev_title)
    active_cats = [ev["cat"] for ev in top_events]

    # ── 핵심 수치 한 줄 (항상 표시) ─────────────────────────────────
    rate_date   = us_rates.get("10Y", {}).get("date", "")
    date_suffix = f"({rate_date[5:].replace('-','/')} 종가)" if rate_date else ""
    chg_2_str   = f"{chg_2:+.1f}bp" if chg_2 else ""
    chg_10_str  = f"{chg_10:+.1f}bp" if chg_10 else ""
    chg_30_str  = f"{us_rates.get('30Y',{}).get('chg_bps',0):+.1f}bp" if rate_30 else ""

    parts = []
    if rate_2:  parts.append(f"2년물 {rate_2:.3f}%({chg_2_str})")
    if rate_10: parts.append(f"10년물 {rate_10:.3f}%({chg_10_str})")
    if rate_30: parts.append(f"30년물 {rate_30:.3f}%({chg_30_str})")
    line_us = "미국 국채금리 " + " | ".join(parts)
    if date_suffix:
        line_us += f"  {date_suffix}"
    if oil_data.get("price"):
        oil_dir = "↑" if oil_chg > 0 else ("↓" if oil_chg < 0 else "")
        line_us += f"  /  WTI ${oil_data['price']:.1f}({oil_chg:+.1f}달러{oil_dir})"

    # ── 이슈·배경 — "이슈 N｜제목 — 설명+수치" 형식 ──────────────────
    line_impact = ""
    import re as _re2

    def _issue_split(ctx, cat, raw_title, lang="en"):
        """ctx → (단문 제목, 상세 설명) 분리. ctx 없으면 카테고리 기본 제목 + 원제목"""
        import re as _re_is
        is_kr = lang == "ko" or bool(_re_is.search(r'[가-힣]', raw_title))
        _rt_l = raw_title.lower()
        if "midterm" in _rt_l or "중간선거" in _rt_l:
            _el_lbl = "미국 중간선거"
        elif "presidential" in _rt_l or "대선" in _rt_l:
            _el_lbl = "미국 대선"
        else:
            _el_lbl = "미국 선거"
        _cat_default = {
            "warsh":"워시 Fed 의장 발언", "powell":"파월 전 의장 발언",
            "fed":"연준 위원 발언", "cpi":"물가 지표 발표",
            "jobs":"고용 지표 발표", "gdp":"GDP 지표 발표",
            "auction": "국내채권 입찰" if is_kr else "미 국채 입찰",
            "buyback":"재무부 국채 바이백",
            "bond_demand":"국채 매수세", "wgbi":"WGBI 편입",
            "kr_close":"국내 채권시장", "bessent":"베센트 장관 발언",
            "tariff":"관세·무역 이슈", "trump":"트럼프 정책",
            "election": _el_lbl, "ism":"ISM/PMI 지표", "oil":"유가·원자재",
        }
        if not ctx:
            return _cat_default.get(cat, "시장 이슈"), raw_title
        if "—" in ctx:
            head, body = ctx.split("—", 1)
            head = _re2.sub(r'\([^)]{0,25}\)', '', head).strip().rstrip("·").strip()
            return head, body.strip()
        return ctx[:35].rstrip("—").strip(), ""

    # 이슈 1: 원인 이벤트 → 금리 결과 연결 ──────────────────────────
    oil_price = oil_data.get("price")
    oil_prev  = oil_data.get("prev", 0)
    oil_pct   = ((oil_chg / oil_prev) * 100) if oil_prev else 0
    if oil_pct <= -5:    oil_lbl = "유가 급락"
    elif oil_pct < -1:   oil_lbl = "유가 하락"
    elif oil_pct >= 5:   oil_lbl = "유가 급등"
    elif oil_pct > 1:    oil_lbl = "유가 상승"
    else:                oil_lbl = ""

    # 원인 찾기: 유가 우선, 없으면 top_events(ism/cpi/jobs/election/gdp)
    issue1_cause_lbl = ""
    issue1_cause_cat = None   # 이슈 2/3 중복 방지용
    if oil_price and abs(oil_pct) >= 1.5:
        issue1_cause_lbl = oil_lbl
        issue1_cause_cat = "oil"
    else:
        for _ev in top_events:
            _ec = _ev.get("cat","")
            _et = _ev.get("title","").lower()
            if _ec == "ism":
                _ism_strong = any(w in _et for w in ["beat","above","expand","상회","strong"])
                # ISM 강세 → 금리 상승 / ISM 부진 → 금리 하락 — 방향 모순 시 스킵
                if _ism_strong and chg_10 < -1.0:
                    continue
                if not _ism_strong and chg_10 > 1.0:
                    continue
                issue1_cause_lbl = "ISM 제조업 강세" if _ism_strong else "ISM 제조업 부진"
            elif _ec == "cpi":
                _cpi_soft = any(w in _et for w in ["below","miss","cool","soft","하회","eases","slows","falls","cools"])
                _cpi_hot  = any(w in _et for w in ["above","beat","hot","surge","jump","상회","rises","jumps","hits"])
                # 방향 모순 방지: CPI 상회인데 금리가 떨어지면 → CPI가 원인이 아님 → 스킵
                if _cpi_hot and chg_10 < -1.0:
                    continue
                # CPI 하회인데 금리가 올라도 → 스킵
                if _cpi_soft and chg_10 > 1.0:
                    continue
                issue1_cause_lbl = "물가 지표 하회" if _cpi_soft else "물가 지표 상회"
            elif _ec == "jobs":
                _jobs_weak = any(w in _et for w in ["weak","miss","slow","decline","부진"])
                # 고용 강세 → 금리 상승 / 고용 부진 → 금리 하락 — 방향 모순 시 스킵
                if not _jobs_weak and chg_10 < -1.0:
                    continue
                if _jobs_weak and chg_10 > 1.0:
                    continue
                issue1_cause_lbl = "고용 부진" if _jobs_weak else "고용 강세"
            elif _ec == "election":
                if "midterm" in _et or "중간선거" in _et:
                    issue1_cause_lbl = "미국 중간선거"
                elif "presidential" in _et or "대선" in _et:
                    issue1_cause_lbl = "미국 대선"
                else:
                    issue1_cause_lbl = "미국 선거"
            elif _ec == "gdp":
                issue1_cause_lbl = "경기 침체 우려"
            if issue1_cause_lbl:
                issue1_cause_cat = _ec
                break

    # 단기·장기 방향 감지
    if rate_2 and rate_10 and abs(chg_2) >= 2 and abs(chg_10) >= 2:
        if chg_2 > 0 and chg_10 < 0:
            rate_spread_note = " (단기 상승·장기 하락)"
        elif chg_2 < 0 and chg_10 > 0:
            rate_spread_note = " (단기 하락·장기 상승)"
        else:
            rate_spread_note = ""
    else:
        rate_spread_note = ""

    # 헤드라인
    if rate_10 and abs(chg_10) >= 0.5:
        rate_dir = "장기금리 하락" if chg_10 < 0 else "장기금리 상승"
        h1 = f"{issue1_cause_lbl}에 {rate_dir}{rate_spread_note}" if issue1_cause_lbl else f"{rate_dir}{rate_spread_note}"
    else:
        h1 = issue1_cause_lbl if issue1_cause_lbl else ""

    # 원인 ctx 가져오기 (이슈 1 설명에 포함)
    issue1_cause_ctx = ""
    if issue1_cause_cat and issue1_cause_cat != "oil":
        for _ev in top_events:
            if _ev.get("cat") == issue1_cause_cat:
                _raw_ctx = _title_to_market_ctx(_ev.get("title",""), issue1_cause_cat)
                if _raw_ctx and "—" in _raw_ctx:
                    issue1_cause_ctx = _raw_ctx.split("—",1)[1].strip()
                elif _raw_ctx:
                    issue1_cause_ctx = _raw_ctx
                break

    # 설명: 원인 설명(있으면) + 유가(있으면) + 10년물 + 2년물
    issue1_detail_parts = []
    if issue1_cause_ctx:
        issue1_detail_parts.append(issue1_cause_ctx.rstrip("."))
    if oil_price and abs(oil_pct) >= 0.5:
        issue1_detail_parts.append(f"WTI ${oil_price:.2f}({oil_chg:+.2f}달러, {oil_pct:+.1f}%)")
    if rate_10:
        dir10 = "로 하락" if chg_10 < -0.5 else ("로 상승" if chg_10 > 0.5 else "으로 보합권")
        issue1_detail_parts.append(f"미 국채 10년물 {rate_10:.3f}%({chg_10:+.1f}bp){dir10}")
    if rate_2:
        dir2 = "로 하락" if chg_2 < -0.5 else ("로 상승" if chg_2 > 0.5 else "으로 보합권")
        issue1_detail_parts.append(f"2년물 {rate_2:.3f}%({chg_2:+.1f}bp){dir2}")

    # 이슈 1은 항상 표시 (rate_10 있으면 무조건)
    if rate_10 and not issue1_detail_parts:
        dir10 = "로 하락" if chg_10 < -0.5 else ("로 상승" if chg_10 > 0.5 else "으로 보합권")
        issue1_detail_parts.append(f"미 국채 10년물 {rate_10:.3f}%({chg_10:+.1f}bp){dir10}")
    if not h1 and rate_10:
        h1 = "장기금리 동향"

    issue1_html = ""
    if h1 and issue1_detail_parts:
        detail_txt = ". ".join(issue1_detail_parts)
        h1_col = "#dc2626" if chg_10 > 2 else ("#2563eb" if chg_10 < -2 else "#334155")
        issue1_html = (
            f'<div style="margin-bottom:7px;padding-bottom:7px;border-bottom:1px solid #f1f5f9">'
            f'<span style="font-size:.72rem;font-weight:700;color:#64748b;margin-right:4px">이슈 1｜</span>'
            f'<span style="font-weight:700;color:{h1_col}">{_html.escape(h1)}</span>'
            f'<span style="color:#475569"> — {_html.escape(detail_txt)}.</span>'
            f'</div>'
        )

    # 연준 발언자 추출 헬퍼
    _FED_SPEAKERS = {
        "logan":"달라스 Fed 로건", "williams":"뉴욕 Fed 윌리엄스",
        "waller":"Fed 월러", "jefferson":"Fed 제퍼슨",
        "bowman":"Fed 보우먼", "daly":"샌프란시스코 Fed 데일리",
        "kashkari":"미니애폴리스 Fed 카시카리", "bostic":"애틀란타 Fed 보스틱",
        "harker":"필라델피아 Fed 하커", "kugler":"Fed 쿠글러",
        "barr":"Fed 바","mester":"클리블랜드 Fed 메스터",
        "goolsbee":"시카고 Fed 굴스비", "cook":"Fed 쿡",
        "powell":"파월 Fed 의장", "warsh":"워시 Fed 의장",
    }

    def _extract_speaker(title_lower):
        for key, name in _FED_SPEAKERS.items():
            if key in title_lower:
                return name
        return ""

    # 이슈 2, 3: Gemini AI 우선 → 키워드 폴백
    event_html_parts = [issue1_html] if issue1_html else []
    issue_num = 2

    ai_issues = generate_ai_issues(all_headlines, rate_10, chg_10, oil_price, oil_chg)
    ai_used = False

    if ai_issues:
        for slot_key in ("issue2", "issue3"):
            slot = ai_issues.get(slot_key)
            if not slot or not slot.get("title"):
                continue
            title_e = _html.escape(slot["title"])
            desc_e  = _html.escape(slot.get("desc", ""))
            desc_html = f'<span style="color:#475569"> — {desc_e}</span>' if desc_e else ""
            event_html_parts.append(
                f'<div style="margin-bottom:7px;padding-bottom:7px;border-bottom:1px solid #f1f5f9">'
                f'<span style="font-size:.72rem;font-weight:700;color:#64748b;margin-right:4px">이슈 {issue_num}｜</span>'
                f'<span style="font-weight:700;color:#334155">{title_e}</span>'
                f'{desc_html}'
                f'</div>'
            )
            issue_num += 1
        ai_used = True

    if not ai_used:
        # 키워드 기반 폴백 (Gemini 없을 때)
        for ev in top_events:
            raw_title = ev.get("title", "")
            source    = ev.get("source", "")
            cat       = ev.get("cat", "")
            lang      = ev.get("lang", "en")
            if not raw_title:
                continue
            if issue1_cause_cat and cat == issue1_cause_cat:
                continue
            ctx = _title_to_market_ctx(raw_title, cat)
            if not ctx:
                continue
            if lang == "ko":
                short_title, desc = _issue_split(ctx, cat, "", lang="ko")
            else:
                short_title, desc = _issue_split(ctx, cat, raw_title, lang="en")
                speaker = _extract_speaker(raw_title.lower())
                if speaker and cat in ("fed","warsh","powell","bessent"):
                    short_title = short_title.replace("연준(Fed) 위원","연준").replace("연준(Fed)","연준")
                    if speaker not in short_title:
                        short_title = f"{speaker} — {short_title}" if short_title else f"{speaker} 발언"
                desc = desc or ""
            desc_html = f'<span style="color:#475569"> — {_html.escape(desc)}</span>' if desc else ""
            src_str   = (f' <span style="color:#94a3b8;font-size:.73rem">{_html.escape(source)}</span>'
                         if source else "")
            event_html_parts.append(
                f'<div style="margin-bottom:7px;padding-bottom:7px;border-bottom:1px solid #f1f5f9">'
                f'<span style="font-size:.72rem;font-weight:700;color:#64748b;margin-right:4px">이슈 {issue_num}｜</span>'
                f'<span style="font-weight:700;color:#334155">{_html.escape(short_title)}</span>'
                f'{desc_html}{src_str}'
                f'</div>'
            )
            issue_num += 1

        # 모순 감지 (키워드 폴백 시에만)
        _US_CATS = {"fed","warsh","powell","cpi","jobs","gdp","buyback",
                    "bessent","tariff","trump","ism","election","bond_demand"}
        _us_active = [c for c in active_cats if c in _US_CATS]
        if _us_active:
            best_ctx = next(
                (_title_to_market_ctx(detected[c].get("title",""), c)
                 for c in _us_active
                 if _title_to_market_ctx(detected[c].get("title",""), c)), "")
            exp_down = any(k in best_ctx for k in ["하락↓","하락 기대","인하","매수","편입"])
            exp_up   = any(k in best_ctx for k in ["상방↑","상승↑","매파","인상","공급 증가"])
            if exp_down and not exp_up and chg_10 >= 3:
                event_html_parts.append(
                    f'<div style="font-size:.78rem;color:#92400e;font-style:italic">'
                    f'⚠ 단, 실제 시장금리는 +{chg_10:.1f}bp 상승 마감 — 시장이 예상과 달리 반응</div>')
            elif exp_up and not exp_down and chg_10 <= -3:
                event_html_parts.append(
                    f'<div style="font-size:.78rem;color:#1d4ed8;font-style:italic">'
                    f'⚠ 단, 실제 시장금리는 {chg_10:.1f}bp 하락 마감 — 매수세 우위</div>')

    # 이슈 슬롯 최소 3개 보장 (빈 슬롯은 플레이스홀더)
    while issue_num <= 3:
        event_html_parts.append(
            f'<div style="margin-bottom:7px;padding-bottom:7px;border-bottom:1px solid #f1f5f9">'
            f'<span style="font-size:.72rem;font-weight:700;color:#64748b;margin-right:4px">이슈 {issue_num}｜</span>'
            f'<span style="color:#94a3b8">추가 이슈 없음</span>'
            f'</div>'
        )
        issue_num += 1

    line_event = "".join(event_html_parts) if event_html_parts else ""

    # 국내 채권시장·조달금리 영향 (의미 있는 날만)
    if is_significant:
        # 야간선물 방향이 있으면 우선, 없으면 US 10Y 기준
        effective_dir = nf_direction  # "up"=국채가격↑=금리↓, "down"=가격↓=금리↑
        if effective_dir is None:
            if chg_10 >= 5:    effective_dir = "down"
            elif chg_10 <= -5: effective_dir = "up"

        if effective_dir == "down":   # 금리 상승
            if abs(chg_10) >= 7 or nf_ticks_num >= 15:
                line_impact = ("국내 채권시장: 장기물 금리 상승↑ 압력 강함 — "
                               "국고채 10년물 동반 상승 예상, 한전채·공기업채 조달금리 상승 불리.")
            else:
                line_impact = ("국내 채권시장: 장기물 금리 소폭 상승↑ 예상 — "
                               "한전채 등 조달금리 소폭 불리, 발행 일정 고려 필요.")
        elif effective_dir == "up":   # 금리 하락
            if abs(chg_10) >= 7 or nf_ticks_num >= 15:
                line_impact = ("국내 채권시장: 장기물 금리 하락↓ 압력 강함 — "
                               "국고채 10년물 동반 하락 예상, 한전채·공기업채 조달금리 개선 기대.")
            else:
                line_impact = ("국내 채권시장: 장기물 금리 소폭 하락↓ 예상 — "
                               "한전채 조달금리 소폭 개선, 발행 여건 양호.")
        elif sig_oil and oil_chg > 2:
            line_impact = ("국내 채권시장: 유가 상승에 따른 인플레 우려 → "
                           "물가연동채 강세, 장기 국고채 소폭 상승↑ 압력 가능.")
        elif sig_oil and oil_chg < -2:
            line_impact = ("국내 채권시장: 유가 하락 → 인플레 완화 기대, "
                           "채권 강세 요인. 단기 영향 제한적.")

        # 단기·장기 스프레드 언급 (2Y 상승 + 10Y 하락 = 역전 심화)
        if rate_2 and rate_10 and chg_2 >= 3 and chg_10 <= -3:
            line_impact += "  단기물(2년) 상승·장기물(10년) 하락 → 장단기 금리차 역전 심화, 경기 침체 우려 신호."
        elif rate_2 and rate_10 and chg_2 <= -3 and chg_10 >= 3:
            line_impact += "  단기물 하락·장기물 상승 → 장단기 스프레드 확대, 경기 회복 기대 반영."

    # ── 국내 채권 뉴스 ────────────────────────────────────────────────
    event_titles = {ev["title"] for ev in top_events if ev.get("title")}
    featured_kr  = [(item[0], item[1]) for item in all_headlines
                    if item[2] == "ko" and item[0] not in event_titles][:3]

    return {
        "chg_10":        chg_10,
        "rate_10":       rate_10,
        "us_rates":      us_rates,
        "is_significant": is_significant,
        "line_us":       line_us,
        "line_night":    line_night,
        "nf_headline":   nf.get("headline", ""),
        "line_event":    line_event,
        "line_impact":   line_impact,
        "line_outlook":  "",          # 하위 호환용 — HTML은 line_impact 사용
        "featured_kr":   featured_kr,
    }


# ── 설정 ────────────────────────────────────────────────────────────
OUTPUT     = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kofia_cache.json")
def _ytd_biz_days():
    today = date.today()
    jan1  = date(today.year, 1, 1)
    d, cnt = jan1, 0
    while d <= today:
        if d.weekday() < 5:
            cnt += 1
        d += timedelta(days=1)
    return cnt + 5  # 여유분

LOOKBACK_DAYS = max(30, _ytd_biz_days())

KOFIA_URL = "https://www.kofiabond.or.kr/proframeWeb/XMLSERVICES/"
KOFIA_HDR = {
    "User-Agent":   "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/124.0",
    "Content-Type": "text/xml; charset=utf-8",
    "Referer":      "https://www.kofiabond.or.kr/",
}

# 한전 포함 전체 공기업 목록
KEPCO = "한국전력공사"
OTHER_ORGS = [
    "한국도로공사","한국가스공사","한국수자원공사","한국토지주택공사",
    "인천국제공항공사","한국주택금융공사","한국장학재단","한국농어촌공사",
    "한국산업단지공단","한국자산관리공사","국가철도공단","부산항만공사",
]
ALL_ORGS = [KEPCO] + OTHER_ORGS

# KOFIA val키 → 개월수
VAL_MONTHS = {
    "val1":3,"val2":6,"val3":9,"val4":12,"val5":18,
    "val6":24,"val7":30,"val8":36,"val9":48,"val10":60,
    "val11":84,"val12":120,
}

# 민평금리 3사 (나이스피앤아이·한국자산평가·KIS자산평가)
THREE_COMPANIES = {"나이스피앤아이", "한국자산평가", "KIS자산평가"}

def avg3(vals: list):
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 3) if len(v) >= 2 else (v[0] if v else None)

# ── 날짜 유틸 ────────────────────────────────────────────────────────

def last_biz(d=None):
    d = d or date.today()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

def prev_biz(d=None):
    d = (d or date.today()) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

def biz_days_list(n=20):
    days, d = [], last_biz()
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return list(reversed(days))

def issue_tenor_label(iss_dt: str, mat_dt: str) -> str:
    """발행일~만기일로 실제 발행 만기 계산 → '3년', '5년' 등"""
    if len(iss_dt) != 8 or len(mat_dt) != 8:
        return ""
    try:
        iss = date(int(iss_dt[:4]), int(iss_dt[4:6]), int(iss_dt[6:]))
        mat = date(int(mat_dt[:4]), int(mat_dt[4:6]), int(mat_dt[6:]))
    except ValueError:
        return ""
    total_m = (mat.year - iss.year) * 12 + (mat.month - iss.month)
    if mat.day < iss.day:
        total_m -= 1
    std = [3, 6, 12, 18, 24, 36, 48, 60, 84, 120]
    nearest = min(std, key=lambda x: abs(x - total_m))
    if abs(nearest - total_m) > 3:
        return f"{total_m // 12}년{total_m % 12}개월" if total_m >= 12 else f"{total_m}개월"
    if nearest < 12:
        return f"{nearest}개월"
    if nearest % 12 == 0:
        return f"{nearest // 12}년"
    return f"{nearest // 12}년{nearest % 12}개월"

def closest_val_key(remain_code: str):
    """잔존기간 코드(YYMMDD) → 가장 가까운 val키. 10년 초과 None."""
    if not remain_code or len(remain_code) < 4:
        return None
    try:
        yy, mm = int(remain_code[:2]), int(remain_code[2:4])
        total = yy * 12 + mm
    except ValueError:
        return None
    if total < 1 or total > 150:
        return None
    return min(VAL_MONTHS, key=lambda k: abs(VAL_MONTHS[k] - total))

# ── ProFrame 공통 ────────────────────────────────────────────────────

def kofia_post(svc, fn, fields: dict) -> str:
    dto_name = list(fields.keys())[0]
    inner    = "".join(f"  <{k}>{v}</{k}>\n" for k, v in fields[dto_name].items())
    xml = (f'<?xml version="1.0" encoding="utf-8"?>\n<message>\n'
           f'  <proframeHeader>\n'
           f'    <pfmAppName>BIS-KOFIABOND</pfmAppName>\n'
           f'    <pfmSvcName>{svc}</pfmSvcName>\n'
           f'    <pfmFnName>{fn}</pfmFnName>\n'
           f'  </proframeHeader>\n  <systemHeader></systemHeader>\n'
           f'  <{dto_name}>\n{inner}  </{dto_name}>\n</message>')
    try:
        r = requests.post(KOFIA_URL, data=xml.encode("utf-8"), headers=KOFIA_HDR, timeout=15)
        return r.content.decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"    KOFIA 오류: {e}")
        return ""

def kofia_items(txt, dto="BISComDspDatDTO"):
    return re.findall(f"<{dto}>(.*?)</{dto}>", txt, re.DOTALL)

def pval(row, k):
    m = re.search(f"<{k}>(.*?)</{k}>", row)
    return m.group(1).strip() if m else ""

# ── 1. 국고채·한전채 민평금리 이력 ──────────────────────────────────

def fetch_ktb_day(yyyymmdd):
    """국고채 3사 평균 3년물 → {"국고채": float}"""
    txt = kofia_post("BISBndSrtPrcSrchSO", "selectDay",
                     {"BISBndSrtPrcDayDTO": {
                         "standardDt": yyyymmdd, "reportCompCd": "A10000",
                         "applyGbCd": "C02",
                         "val1":"Y","val2":"Y","val3":"Y","val4":"Y","val5":"Y",
                     }})
    company_vals = []
    for row in kofia_items(txt, "BISBndSrtPrcDayDTO"):
        if (pval(row,"largeCategoryMrk")=="국채" and
                pval(row,"typeNmMrk")=="국고채권" and
                pval(row,"koreanShotNm") in THREE_COMPANIES):
            v = pval(row, "val8")
            if v:
                try: company_vals.append(float(v))
                except ValueError: pass
    result = avg3(company_vals)
    return {"국고채": result} if result else {}

def fetch_org_minp(yyyymmdd):
    """공기업별 3사 평균 전 만기 → {org: {val_key: rate}}"""
    txt = kofia_post("BISBndSrtPrcSrchSO", "selectDay2",
                     {"BISBndSrtPrcDayDTO": {
                         "standardDt": yyyymmdd, "reportCompCd": "A10000",
                         "applyGbCd": "C02",
                         "val1":"Y","val2":"Y","val3":"Y","val4":"Y","val5":"Y",
                     }})
    # 3사별 값 수집
    raw = {}  # {org: {vk: [val, ...]}}
    for row in kofia_items(txt, "BISBndSrtPrcDayDTO"):
        org  = pval(row, "typeNmMrk")
        comp = pval(row, "koreanShotNm")
        if comp not in THREE_COMPANIES:
            continue
        for vk in VAL_MONTHS:
            v = pval(row, vk)
            if v:
                try:
                    raw.setdefault(org, {}).setdefault(vk, []).append(float(v))
                except ValueError:
                    pass
    # 3사 평균 계산
    result = {}
    for org, vk_map in raw.items():
        avgs = {vk: avg3(vals) for vk, vals in vk_map.items() if avg3(vals) is not None}
        if avgs:
            result[org] = avgs
    return result

def collect_kofia_history():
    print("[ KOFIA 국고채·한전채 민평금리 수집 ]")
    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    biz_list  = biz_days_list(LOOKBACK_DAYS)
    need = [d for d in biz_list
            if not (cache.get(d.strftime("%Y-%m-%d"), {}).get("국고채")
                    and cache.get(d.strftime("%Y-%m-%d"), {}).get("한전채"))]

    fetched = 0
    for d in sorted(need, reverse=True):
        if fetched >= 30:          # 한 번에 최대 30일 백필
            break
        dk = d.strftime("%Y-%m-%d")
        ds = d.strftime("%Y%m%d")
        data = {}
        data.update(fetch_ktb_day(ds))
        org_data = fetch_org_minp(ds)
        kepco = org_data.get(KEPCO, {})
        if kepco.get("val8"):
            data["한전채"] = kepco["val8"]
        if data.get("국고채") and data.get("한전채"):
            cache[dk] = data
            print(f"  ✓ {dk}: 국고={data['국고채']}%, 한전={data['한전채']}%")
            fetched += 1

    # 캐시 보관: 당해 연도 1월 1일 이후
    cutoff = date(date.today().year, 1, 1).strftime("%Y-%m-%d")
    cache  = {k: v for k, v in cache.items() if k >= cutoff and v.get("국고채") and v.get("한전채")}
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)

    chart  = {d.strftime("%Y-%m-%d"): cache[d.strftime("%Y-%m-%d")]
              for d in biz_list if cache.get(d.strftime("%Y-%m-%d"))}
    latest = {}
    for d in reversed(biz_list):
        dk = d.strftime("%Y-%m-%d")
        if cache.get(dk):
            latest = {**cache[dk], "날짜": dk}
            break
    return chart, latest

# ── 2. 발행실적 수집 (한전 포함 전체) ───────────────────────────────

def collect_kepco_rates_ytd():
    """KOFIA에서 올해 전력채 발행금리 수집 (차트용, 민평 조회 없음)"""
    print("[ KOFIA 전력채 연초~현재 발행금리 수집 ]")
    today  = last_biz()
    jan1   = date(today.year, 1, 1)
    start  = jan1.strftime("%Y%m%d")
    end    = today.strftime("%Y%m%d")

    txt = kofia_post("BISIssInfoSntcSrchSO", "list",
                     {"BISComDspDatDTO": {
                         "val1": "ISS", "val2": start, "val3": end,
                         "val4": "3", "val5": "", "val6": "", "val7": "",
                     }})
    rows = kofia_items(txt, "BISComDspDatDTO")
    acc  = {}   # {date: [total_원, weighted_sum]}
    for row in rows:
        name = pval(row, "val1")
        if KEPCO not in name: continue
        if "MBS" in name or "유동화" in name: continue
        iss_dt = pval(row, "val3")
        amount = pval(row, "val6")
        coupon = pval(row, "val9")
        iss_fmt = f"{iss_dt[:4]}-{iss_dt[4:6]}-{iss_dt[6:]}" if len(iss_dt)==8 else iss_dt
        try:
            amt  = int(amount) * 100_000_000
            rate = float(coupon)
        except (ValueError, TypeError):
            continue
        if iss_fmt not in acc:
            acc[iss_fmt] = [0, 0.0]
        acc[iss_fmt][0] += amt
        acc[iss_fmt][1] += amt * rate

    rate_by_date = {d: round(v[1]/v[0], 3) for d, v in acc.items() if v[0]}
    amt_by_date  = {d: v[0] // 100_000_000   for d, v in acc.items() if v[0]}
    print(f"  → 전력채 발행금리 {len(rate_by_date)}일치 수집")
    return rate_by_date, amt_by_date


def _mofe_fetch(url, params=None):
    """curl로 mofe.go.kr 요청 (Python requests는 IP 차단됨)"""
    full_url = url
    if params:
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        full_url = f"{url}?{qs}"
    try:
        res = subprocess.run(
            ["curl", "-s", "-L", "--max-time", "20", "-k",
             "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
             "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
             "-H", "Accept-Language: ko-KR,ko;q=0.9,en-US;q=0.8",
             "-H", "Referer: https://mofe.go.kr/",
             full_url],
            capture_output=True, text=True, timeout=25
        )
        print(f"    curl exit={res.returncode} len={len(res.stdout)} stderr={res.stderr[:120]!r}")
        if res.stdout:
            print(f"    response[:200]={res.stdout[:200]!r}")
        return res.stdout
    except Exception as e:
        print(f"    curl 오류: {e}")
        return ""


def collect_ktb3y_rates_ytd():
    """기재부 mofe.go.kr에서 올해 국고채 3년물 경쟁입찰 낙찰금리 수집"""
    print("[ 기재부 국고채 3년물 경쟁입찰 낙찰금리 수집 ]")
    LIST_URL   = "https://mofe.go.kr/st/fnancstats/ktb50201.do"
    DETAIL_URL = "https://mofe.go.kr/st/fnancstats/updateTbFnancstatsView.do"
    year = str(date.today().year)
    serials_3y = []

    try:
        for page_idx in range(1, 8):
            html_text = _mofe_fetch(LIST_URL, {"pageIndex": page_idx})
            if not html_text or len(html_text) < 500:
                print(f"  페이지 {page_idx} 응답 없음")
                break

            rows_html = re.findall(r'<tr[^>]*>(.*?)</tr>', html_text, re.DOTALL)
            any_this_year = False

            for row in rows_html:
                sid_m = re.search(r'(MOSF_\d+)', row)
                if not sid_m:
                    continue
                sid = sid_m.group(1)

                t_m = re.search(r'<td[^>]*class="[^"]*(?:tit|title|subject)[^"]*"[^>]*>(.*?)</td>', row, re.DOTALL)
                title = re.sub(r'<[^>]+>', '', t_m.group(1)).strip() if t_m else ""

                d_m = re.search(r'(\d{4}\.\d{2}\.\d{2})', row)
                reg_date = d_m.group(1) if d_m else ""

                if reg_date.startswith(year):
                    any_this_year = True
                if not reg_date.startswith(year):
                    continue

                if "3년물" in title and "경쟁입찰" in title and "결과" in title:
                    if sid not in serials_3y:
                        serials_3y.append(sid)
                        print(f"  발견: {reg_date} | {title[:45]}")

            if not any_this_year and page_idx > 1:
                break

    except Exception as e:
        print(f"  목록 조회 오류: {e}")
        return {}, {}

    if not serials_3y:
        print("  3년물 경쟁입찰 결과 없음")
        return {}, {}

    rate_by_date = {}
    amt_by_date  = {}

    for sid in serials_3y:
        try:
            content = _mofe_fetch(DETAIL_URL, {"searchSn": sid, "type": "ktb50201"})
            if not content:
                continue

            cn_m = (re.search(r'<input[^>]*id="cn"[^>]*value="([^"]*)"', content) or
                    re.search(r'<input[^>]*value="([^"]*)"[^>]*id="cn"', content))
            if not cn_m:
                continue
            cn = _html.unescape(cn_m.group(1)).replace('\xa0', ' ')

            iss_m = re.search(r"발행일\s*[:：]\s*'?(\d{2})\.(\d{1,2})\.(\d{1,2})", cn)
            if not iss_m:
                continue
            iss_date = (f"20{iss_m.group(1)}-"
                        f"{int(iss_m.group(2)):02d}-"
                        f"{int(iss_m.group(3)):02d}")

            rm = re.search(r"가중평균낙찰금리\s*[:：]\s*([0-9]+\.[0-9]+)", cn)
            if not rm:
                continue
            rate = float(rm.group(1))

            am  = re.search(r"낙찰금액\s*[:：]\s*([0-9,]+)\s*억", cn)
            amt = int(am.group(1).replace(",", "")) if am else 0

            rate_by_date[iss_date] = rate
            if amt:
                amt_by_date[iss_date] = amt
            print(f"  {iss_date}: {rate}%  {amt}억원")

        except Exception as e:
            print(f"  {sid} 상세조회 오류: {e}")

    print(f"  → 국고채 3년 발행금리 {len(rate_by_date)}일치 수집")
    return rate_by_date, amt_by_date


def collect_issuance(days=7):
    print(f"[ KOFIA 발행실적 수집 (최근 {days}일, 한전 포함) ]")
    end_dt   = last_biz()
    start_dt = end_dt - timedelta(days=days + 5)

    txt = kofia_post("BISIssInfoSntcSrchSO", "list",
                     {"BISComDspDatDTO": {
                         "val1": "ISS",
                         "val2": start_dt.strftime("%Y%m%d"),
                         "val3": end_dt.strftime("%Y%m%d"),
                         "val4": "3",
                         "val5": "", "val6": "", "val7": "",
                     }})
    rows = kofia_items(txt, "BISComDspDatDTO")
    cnt  = re.search(r"<dbio_total_count_>(\d+)", txt)
    print(f"  특수채 전체 {cnt.group(1) if cnt else '?'}건 처리 중")

    result = []
    for row in rows:
        name   = pval(row, "val1")
        iss_dt = pval(row, "val3")
        mat_dt = pval(row, "val4")
        remain = pval(row, "val5")
        amount = pval(row, "val6")
        coupon = pval(row, "val9")

        # 한전 또는 기타 공기업 판별
        if KEPCO in name:
            org = KEPCO
        else:
            org = next((o for o in OTHER_ORGS if o in name), None)
        if not org:
            continue
        if "MBS" in name or "유동화" in name:
            continue

        tenor   = issue_tenor_label(iss_dt, mat_dt)
        iss_fmt = f"{iss_dt[:4]}-{iss_dt[4:6]}-{iss_dt[6:]}" if len(iss_dt)==8 else iss_dt
        mat_fmt = f"{mat_dt[:4]}-{mat_dt[4:6]}-{mat_dt[6:]}" if len(mat_dt)==8 else ""
        result.append({
            "org":      org,
            "is_kepco": org == KEPCO,
            "name":     name[:35],
            "date":     iss_fmt,
            "mat_dt":   mat_fmt,
            "tenor":    tenor,
            "remain":   remain,
            "amount":   f"{int(amount):,}" if amount.isdigit() else amount,
            "rate":     coupon,
            "minp":     None,
            "minp_date": "",
        })

    result.sort(key=lambda x: (-int(x["date"].replace("-", "")), x["org"]))

    # 민평금리 매핑 (발행일 전 영업일 기준)
    dates_needed = {}
    for r in result:
        try:
            iss_d = date.fromisoformat(r["date"])
        except ValueError:
            continue
        ld = prev_biz(iss_d)
        dates_needed.setdefault(ld.strftime("%Y%m%d"), ld.strftime("%m/%d"))

    minp_by_date = {}
    for ds, lbl in dates_needed.items():
        print(f"  민평금리 조회: {ds[:4]}-{ds[4:6]}-{ds[6:]}")
        minp_by_date[ds] = fetch_org_minp(ds)

    for r in result:
        try:
            iss_d = date.fromisoformat(r["date"])
        except ValueError:
            continue
        ld  = prev_biz(iss_d)
        ds  = ld.strftime("%Y%m%d")
        lbl = ld.strftime("%m/%d")
        org_minp = minp_by_date.get(ds, {}).get(r["org"], {})
        vk = closest_val_key(r["remain"])
        if vk and vk in org_minp:
            r["minp"]      = org_minp[vk]
            r["minp_date"] = lbl

    print(f"  → 발행실적 총 {len(result)}건 (한전 {sum(1 for r in result if r['is_kepco'])}건 포함)")
    return result

# ── 3. 차입금 현황 관리 ─────────────────────────────────────────────

DEBT_FILE    = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debt_positions.json")
DEBT_HISTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debt_history.json")
DEBT_MATURED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debt_matured.json")
EXCEL_FILE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "업로드 파일(26.5.19).xlsx")
DEBT_BOND_CATS = {"전력채", "단기사채", "외화채권"}

def debt_classify(name):
    if name in {"전력채","단기사채","외화채권","중장기기업어음","은행차입"}:
        return name
    if name in {"나이지리아","남북협력기금","농어촌융자금"}:
        return "기타"
    return None

def init_debt_from_excel():
    try:
        import openpyxl
    except ImportError:
        print("  openpyxl 없음 — pip3 install openpyxl"); return []
    if not os.path.exists(EXCEL_FILE):
        print(f"  엑셀 파일 없음: {EXCEL_FILE}"); return []
    wb = openpyxl.load_workbook(EXCEL_FILE, data_only=True)
    ws = wb['raw']
    positions = []
    for row_idx, row in enumerate(ws.iter_rows(min_row=3, max_row=ws.max_row, values_only=True), start=3):
        name = row[4]; bal = row[9]; cat = debt_classify(name)
        if not cat or not bal or bal <= 0: continue
        mat = row[16]; iss = row[15]; rate = row[8]
        def _d(v):
            if hasattr(v,"date"): return v.date().isoformat()
            return v.isoformat() if v else None
        mat_s, iss_s = _d(mat), _d(iss)
        uid = f"{cat}|{iss_s}|{mat_s}|{int(bal)}|r{row_idx}"
        positions.append({"id":uid,"category":cat,"amount":int(bal),
            "issuance_date":iss_s,"maturity_date":mat_s,
            "rate":float(rate) if isinstance(rate,(int,float)) and rate else None,
            "source":"excel"})
    print(f"  엑셀 초기화: {len(positions)}건 로드")
    return positions

def load_debt_positions():
    if os.path.exists(DEBT_FILE):
        with open(DEBT_FILE, encoding="utf-8") as f: return json.load(f)
    print("[ 차입금 초기화: 엑셀에서 로드 ]")
    positions = init_debt_from_excel()
    save_debt_positions(positions)
    return positions

def save_debt_positions(positions):
    with open(DEBT_FILE,"w",encoding="utf-8") as f:
        json.dump(positions, f, ensure_ascii=False, indent=2)

def get_debt_summary(positions):
    from collections import defaultdict
    by = defaultdict(int)
    for p in positions: by[p["category"]] += p["amount"]
    사채 = sum(by[c] for c in DEBT_BOND_CATS)
    사채외 = sum(v for c,v in by.items() if c not in DEBT_BOND_CATS)
    return {"전력채":by["전력채"],"단기사채":by["단기사채"],"외화채권":by["외화채권"],
            "중장기기업어음":by["중장기기업어음"],"은행차입":by["은행차입"],"기타":by["기타"],
            "사채":사채,"사채외":사채외,"합계":사채+사채외}

def _load_history():
    if not os.path.exists(DEBT_HISTORY): return {}
    with open(DEBT_HISTORY,encoding="utf-8") as f: return json.load(f)

def save_debt_snapshot(summary, date_str):
    h = _load_history(); h[date_str] = summary
    if len(h) > 90: del h[sorted(h)[0]]
    with open(DEBT_HISTORY,"w",encoding="utf-8") as f: json.dump(h,f,ensure_ascii=False,indent=2)

def get_snapshot(date_str): return _load_history().get(date_str)

SEIBRO_URL = "https://seibro.or.kr/websquare/engine/proworks/callServletService.jsp"
SEIBRO_HDR = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Content-Type": "application/xml; charset=UTF-8",
    "Referer": "https://seibro.or.kr/websquare/control.jsp?w2xPath=/IPORTAL/user/moneyMarke/BIP_CNTS04010V.xml",
    "Origin": "https://seibro.or.kr",
    "X-Requested-With": "XMLHttpRequest",
}
KEPCO_CUSTNO = "1576"

def collect_seibro_stb(start_dt: str, end_dt: str) -> list:
    """SEIBRO에서 한전 단기사채 목록 수집 (날짜 형식: YYYYMMDD)"""
    print(f"  SEIBRO 단기사채 조회: {start_dt[:4]}-{start_dt[4:6]}-{start_dt[6:]} ~ {end_dt[:4]}-{end_dt[4:6]}-{end_dt[6:]}")
    body = (
        f'<reqParam action="issuSecnPListEL1" task="ksd.safe.bip.cnts.MoneyMarke.process.EstpIssuSecnPTask">'
        f'<MENU_NO value="134"/>'
        f'<CMM_BTN_ABBR_NM value="total_search,openall,print,hwp,word,pdf,searchIcon,searchIcon,seach,xls,"/>'
        f'<W2XPATH value="/IPORTAL/user/moneyMarke/BIP_CNTS04010V.xml"/>'
        f'<ISSUCO_CUSTNO value="{KEPCO_CUSTNO}"/>'
        f'<ISIN value=""/>'
        f'<ic_start value="{start_dt}"/>'
        f'<ic_end value="{end_dt}"/>'
        f'<ic_start2 value=""/><ic_end2 value=""/>'
        f'<START_PAGE value="1"/><END_PAGE value="200"/>'
        f'<INDTP_CLSF_NO value=""/>'
        f'</reqParam>'
    )
    try:
        r = requests.post(SEIBRO_URL, data=body.encode("utf-8"), headers=SEIBRO_HDR, timeout=15)
        txt = r.content.decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"    SEIBRO 오류: {e}")
        return []

    items = re.findall(r"<result>(.*?)</result>", txt, re.DOTALL)
    result = []
    for item in items:
        def gv(k):
            m = re.search(f'<{k} value="(.*?)"/>', item)
            return m.group(1).strip() if m else ""
        issu_dt = gv("ISSU_DT")
        xpir_dt = gv("XPIR_DT")
        face_amt = gv("FACE_AMT")
        isin = gv("ISIN_NO") or gv("SCRS_ISIN_CD") or gv("ISIN") or ""
        if not issu_dt or not face_amt:
            continue
        iss_fmt = f"{issu_dt[:4]}-{issu_dt[4:6]}-{issu_dt[6:]}"
        mat_fmt = f"{xpir_dt[:4]}-{xpir_dt[4:6]}-{xpir_dt[6:]}" if len(xpir_dt) == 8 else ""
        try:
            amt = int(face_amt)
        except ValueError:
            continue
        result.append({"issuance_date": iss_fmt, "maturity_date": mat_fmt, "amount": amt, "isin": isin})
    print(f"    → 한전 단기사채 {len(result)}건")
    return result

def update_debt_pm(positions, issuances):
    today_s = last_biz().isoformat()

    # 오늘 발행된 구형(4-pipe) SEIBRO 항목 제거 → ISIN 기반으로 재추가
    old_seibro = [p for p in positions if
                  p.get("source") == "seibro" and
                  p.get("issuance_date") == today_s and
                  p["id"].count("|") == 4]
    if old_seibro:
        print(f"  구형 SEIBRO 항목 제거(재수집): {len(old_seibro)}건")
        positions = [p for p in positions if p not in old_seibro]

    # 만기 도래 포지션 → debt_matured.json에 기록
    matured_now = [p for p in positions
                   if p.get("category") != "은행차입"
                   and p.get("maturity_date")
                   and p["maturity_date"] <= today_s]
    if matured_now:
        matured_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debt_matured.json")
        try:
            existing = json.load(open(matured_file)) if os.path.exists(matured_file) else []
        except Exception:
            existing = []
        existing_ids = {p["id"] for p in existing}
        for p in matured_now:
            if p["id"] not in existing_ids:
                existing.append(p)
                existing_ids.add(p["id"])
        with open(matured_file, "w") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)

    before  = len(positions)
    # 은행차입은 수동 관리 항목이므로 만기 자동 차감 제외
    positions = [p for p in positions if p.get("category") == "은행차입" or not p["maturity_date"] or p["maturity_date"] > today_s]
    if before-len(positions): print(f"  만기 차감: {before-len(positions)}건")

    existing_ids  = {p["id"] for p in positions}
    existing_keys = {(p["category"], p.get("issuance_date",""), p.get("maturity_date","") or "", p["amount"])
                     for p in positions}
    added = 0

    # KOFIA 전력채 신규 추가
    for iss in issuances:
        if not iss.get("is_kepco"): continue
        try: amt = int(iss["amount"].replace(",","")) * 100_000_000
        except (ValueError,AttributeError): continue
        mat_s = iss.get("mat_dt","") or ""
        key   = ("전력채", iss["date"], mat_s, amt)
        if key in existing_keys: continue
        uid = f"전력채|{iss['date']}|{mat_s}|{amt}|kofia"
        try:
            _r = float(iss["rate"]) if iss.get("rate") else None
        except (ValueError, TypeError):
            _r = None
        positions.append({"id":uid,"category":"전력채","amount":amt,
            "issuance_date":iss["date"],"maturity_date":mat_s or None,
            "rate":_r,"source":"kofia"})
        existing_keys.add(key); added += 1
    if added: print(f"  신규 전력채 추가: {added}건")

    # SEIBRO 단기사채 신규 추가 (최근 60일 월별 분할 조회 → 누락 방지)
    today_dt = last_biz()
    # 60일 전부터 월별로 조회 (300건 한계 회피)
    from datetime import timedelta as _td
    start_dt = today_dt - _td(days=60)
    stb_list  = []
    cur = start_dt
    while cur <= today_dt:
        # 월말 계산
        if cur.month == 12:
            m_end = cur.replace(year=cur.year+1, month=1, day=1) - _td(days=1)
        else:
            m_end = cur.replace(month=cur.month+1, day=1) - _td(days=1)
        m_end = min(m_end, today_dt)
        chunk = collect_seibro_stb(cur.strftime("%Y%m%d"), m_end.strftime("%Y%m%d"))
        stb_list.extend(chunk)
        cur = m_end + _td(days=1)
    stb_added = 0
    for stb in stb_list:
        isin = stb.get("isin", "")
        uid = f"단기사채|{isin}|seibro" if isin else \
              f"단기사채|{stb['issuance_date']}|{stb['maturity_date']}|{stb['amount']}|seibro"
        if uid in existing_ids:
            continue
        if not isin:
            key = ("단기사채", stb["issuance_date"], stb["maturity_date"], stb["amount"])
            if key in existing_keys:
                continue
            existing_keys.add(key)
        positions.append({"id":uid,"category":"단기사채","amount":stb["amount"],
            "issuance_date":stb["issuance_date"],"maturity_date":stb["maturity_date"] or None,
            "rate":None,"source":"seibro"})
        existing_ids.add(uid); stb_added += 1
    if stb_added: print(f"  신규 단기사채 추가: {stb_added}건")

    return positions

def collect_debt(issuances):
    print("[ 차입금 현황 업데이트 ]")
    KST   = timezone(timedelta(hours=9))
    is_pm = datetime.now(KST).hour >= 15
    today = last_biz(); yesterday = prev_biz(today)
    positions = load_debt_positions()
    if is_pm:
        positions = update_debt_pm(positions, issuances)
        save_debt_positions(positions)
        summary = get_debt_summary(positions)
        save_debt_snapshot(summary, today.isoformat())
        as_of  = today.isoformat()
        prev_s = get_snapshot(yesterday.isoformat())
    else:
        as_of  = yesterday.isoformat()
        snap   = get_snapshot(yesterday.isoformat())
        summary = snap if snap else get_debt_summary(positions)
        prev_s  = get_snapshot(prev_biz(yesterday).isoformat())
    return summary, prev_s, as_of, is_pm


def calc_ytd_debt_flows(positions):
    """올해 카테고리별 차입(발행) 금액 계산"""
    year = str(date.today().year)
    cats = ["전력채", "단기사채", "외화채권", "중장기기업어음", "은행차입"]
    borrow = {cat: sum(p["amount"] for p in positions
                       if p["category"] == cat
                       and (p.get("issuance_date") or "").startswith(year))
              for cat in cats}
    return borrow


def calc_ytd_repay():
    """올해 만기 상환금액 (debt_matured.json 기준)"""
    year = str(date.today().year)
    cats = ["전력채", "단기사채", "외화채권", "중장기기업어음", "은행차입"]
    repay = {c: 0 for c in cats}
    if not os.path.exists(DEBT_MATURED):
        return repay
    try:
        for p in json.load(open(DEBT_MATURED)):
            cat = p.get("category", "")
            if cat in repay and (p.get("maturity_date") or "").startswith(year):
                repay[cat] += p.get("amount", 0)
    except Exception:
        pass
    return repay


# ── 4. 채권 발행 통계 ───────────────────────────────────────────────

def _fetch_issu_stat(start: str, end: str, val4: str):
    """KOFIA에서 기간·종류별 발행 합계(억원) 반환 → (total_억, kepco_억)"""
    txt = kofia_post("BISIssInfoSntcSrchSO", "list",
                     {"BISComDspDatDTO": {
                         "val1": "ISS", "val2": start, "val3": end,
                         "val4": val4, "val5": "", "val6": "", "val7": "",
                     }})
    rows = kofia_items(txt, "BISComDspDatDTO")
    total = kepco = 0
    for row in rows:
        amt = pval(row, "val6")
        if not amt.isdigit(): continue
        total += int(amt)
        if "한국전력" in pval(row, "val1"):
            kepco += int(amt)
    return total, kepco

def collect_issu_stats():
    """올해·작년 채권 발행 통계 수집 — 캐시 포함"""
    print("[ 채권 발행 통계 수집 ]")
    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    today = date.today()
    this_year = str(today.year)
    last_year = str(today.year - 1)
    cache_key  = f"issu_stats_{today.isoformat()}"

    if cache_key in cache:
        print("  캐시 사용")
        return cache[cache_key]

    # 국채(1), 지방채(2), 특수채(3), 금융채(4), 회사채(5) — 단기사채 제외
    CODES = ["1", "2", "3", "4", "5"]
    result = {}
    for year, start, end in [
        (this_year, f"{this_year}0101", today.strftime("%Y%m%d")),
        (last_year, f"{last_year}0101", f"{last_year}1231"),
    ]:
        grand = ktb = speical = kepco = 0
        for code in CODES:
            tot, kep = _fetch_issu_stat(start, end, code)
            grand += tot
            if code == "1": ktb     = tot
            if code == "3": speical = tot; kepco = kep
        result[year] = {
            "전력채": kepco,
            "특수채": speical,
            "국채":   ktb,
            "전체":   grand,
        }
        print(f"  {year}: 전력채 {kepco/10000:.2f}조 / 특수채 {speical/10000:.2f}조 / "
              f"국채 {ktb/10000:.2f}조 / 전체 {grand/10000:.2f}조")

    cache[cache_key] = result
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    return result

def issu_stats_section_html(stats: dict) -> str:
    if not stats: return ""
    today   = date.today()
    this_yr = str(today.year)
    last_yr = str(today.year - 1)

    def fmt조(v): return f"{v/10000:.2f}조"

    def year_data(yr):
        d = stats.get(yr, {})
        kepco   = d.get("전력채", 0)
        special = d.get("특수채", 0)
        ktb     = d.get("국채",   0)
        total   = d.get("전체",   0)
        other_special = special - kepco          # 특수채 중 전력채 제외
        other_total   = total - special - ktb    # 전체 중 특수채·국채 제외
        return kepco, other_special, ktb, other_total, special, total

    def year_html(yr):
        kepco, other_sp, ktb, other_tot, special, total = year_data(yr)
        label = f"{yr}년 ({today.strftime('%m/%d')} 기준)" if yr == this_yr else f"{yr}년 (연간)"

        # ── 상단 강조 카드: 전력채 ──
        sp_pct  = f"{kepco/special*100:.1f}%" if special else "–"
        tot_pct = f"{kepco/total*100:.1f}%"   if total  else "–"
        highlight = f'''
<div style="background:linear-gradient(135deg,#fff7ed,#ffedd5);border:2px solid #f97316;border-radius:14px;padding:20px 24px;margin-bottom:16px;display:flex;align-items:center;gap:24px;flex-wrap:wrap;max-width:544px">
  <div>
    <div style="font-size:.78rem;color:#ea580c;font-weight:600;margin-bottom:4px">⚡ 전력채 연간 발행액</div>
    <div style="font-size:2.2rem;font-weight:700;color:#c2410c">{fmt조(kepco)}</div>
  </div>
  <div style="display:flex;gap:20px;flex-wrap:wrap">
    <div style="text-align:center">
      <div style="font-size:.72rem;color:#92400e">특수채 내 비중</div>
      <div style="font-size:1.3rem;font-weight:700;color:#f97316">{sp_pct}</div>
    </div>
    <div style="text-align:center">
      <div style="font-size:.72rem;color:#92400e">전체 채권 내 비중</div>
      <div style="font-size:1.3rem;font-weight:700;color:#f97316">{tot_pct}</div>
    </div>
  </div>
</div>'''

        # ── 도넛 차트 + 수평 바 ──
        chart_id = f"statChart_{yr}"
        kepco_v   = round(kepco/10000, 2)
        other_v   = round(other_sp/10000, 2)
        ktb_v     = round(ktb/10000, 2)
        othertot_v= round(other_tot/10000, 2)

        def hbar(label, val, total_val, color):
            pct = min(int(val/total_val*100), 100) if total_val else 0
            return f'''
<div style="margin-bottom:10px">
  <div style="display:flex;justify-content:space-between;font-size:.8rem;margin-bottom:3px">
    <span style="color:#475569">{label}</span>
    <span style="font-weight:600;color:{color}">{fmt조(val)} <span style="font-weight:400;color:#94a3b8">({pct}%)</span></span>
  </div>
  <div style="background:#e2e8f0;border-radius:4px;height:10px">
    <div style="background:{color};width:{pct}%;height:10px;border-radius:4px;transition:width .4s"></div>
  </div>
</div>'''

        bars = (hbar("⚡ 전력채",       kepco,     total, "#f97316") +
                hbar("특수채(전력채 외)", other_sp,  total, "#a78bfa") +
                hbar("국채",            ktb,       total, "#3b82f6") +
                hbar("기타(금융채·회사채 등)", other_tot, total, "#94a3b8"))

        total_label = fmt조(total)
        donut_script = f"""
<script>
(function(){{
  var ctx=document.getElementById('{chart_id}').getContext('2d');
  var totalLabel='{total_label}';
  new Chart(ctx,{{
    type:'doughnut',
    data:{{
      labels:['전력채','특수채(전력채외)','국채','기타'],
      datasets:[{{
        data:[{kepco_v},{other_v},{ktb_v},{othertot_v}],
        backgroundColor:['#f97316','#a78bfa','#3b82f6','#cbd5e1'],
        borderWidth:2,borderColor:'#fff',
        hoverOffset:8
      }}]
    }},
    options:{{
      cutout:'62%',
      plugins:{{
        legend:{{position:'bottom',labels:{{font:{{size:11}},padding:10}}}},
        tooltip:{{callbacks:{{label:function(c){{return c.label+': '+c.parsed.toFixed(2)+'조원'}}}}}},
        beforeDraw:undefined
      }}
    }},
    plugins:[{{
      id:'centerText',
      beforeDraw:function(chart){{
        var ca=chart.chartArea,ctx=chart.ctx;
        var cx=(ca.left+ca.right)/2,cy=(ca.top+ca.bottom)/2;
        ctx.restore();
        ctx.font='bold 12px Noto Sans KR,sans-serif';
        ctx.textBaseline='middle';
        ctx.textAlign='center';
        ctx.fillStyle='#64748b';
        ctx.fillText('전체', cx, cy-10);
        ctx.font='bold 14px Noto Sans KR,sans-serif';
        ctx.fillStyle='#0f2a4a';
        ctx.fillText(totalLabel, cx, cy+10);
        ctx.save();
      }}
    }}]
  }});
}})();
</script>"""

        return f'''<div id="stat_{yr}" class="stat-panel">
<p style="font-size:.8rem;color:#64748b;margin-bottom:12px">{label}</p>
{highlight}
<div style="display:grid;grid-template-columns:220px 300px;gap:24px;align-items:center;flex-wrap:wrap">
  <div><canvas id="{chart_id}" style="max-height:220px"></canvas></div>
  <div>{bars}</div>
</div>
{donut_script}
</div>'''

    this_html = year_html(this_yr)
    last_html = year_html(last_yr)

    return f"""
<section>
  <h2 style="border-left-color:#7c3aed">채권 발행 통계</h2>
  <div style="margin-bottom:14px">
    <button onclick="showStat('{this_yr}')" id="btn_{this_yr}"
      style="margin-right:8px;padding:6px 18px;border-radius:20px;border:2px solid #2563eb;background:#2563eb;color:#fff;font-size:.83rem;cursor:pointer;font-weight:600">올해({this_yr})</button>
    <button onclick="showStat('{last_yr}')" id="btn_{last_yr}"
      style="padding:6px 18px;border-radius:20px;border:2px solid #cbd5e1;background:#fff;color:#64748b;font-size:.83rem;cursor:pointer;font-weight:600">작년({last_yr})</button>
  </div>
  {this_html}
  {last_html}
</section>
<script>
function showStat(yr){{
  ['{this_yr}','{last_yr}'].forEach(function(y){{
    document.getElementById('stat_'+y).style.display = y===yr?'block':'none';
    var btn=document.getElementById('btn_'+y);
    if(y===yr){{btn.style.background='#2563eb';btn.style.color='#fff';btn.style.borderColor='#2563eb';}}
    else{{btn.style.background='#fff';btn.style.color='#64748b';btn.style.borderColor='#cbd5e1';}}
  }});
}}
showStat('{this_yr}');
</script>"""

# ── 5. HTML 생성 ────────────────────────────────────────────────────

def build_chart_data(chart, kepco_rate_by_date=None, ktb_rate_by_date=None):
    dates   = sorted(chart.keys())
    labels  = [d[5:].replace("-", "/") for d in dates]
    spreads = [round(chart[d]["한전채"] - chart[d]["국고채"], 4) for d in dates]

    # 금리 y축 범위: 최소 2.0% 고정, 상단은 데이터 기반
    rates = ([chart[d]["국고채"] for d in dates] + [chart[d]["한전채"] for d in dates])
    rates = [r for r in rates if r is not None]
    rate_min = 2.5
    rate_max = round(max(rates) + 0.15, 2) if rates else 4.5

    # 스프레드 y2 범위: 스프레드가 금리선 아래 표시되도록 max를 넓게
    valid    = [s for s in spreads if s is not None]
    raw_max  = max(valid) if valid else 0.40
    sprd_min = 0.0
    sprd_max = round(raw_max * 1.75, 2)  # 스프레드가 차트 하단 ~57% 구간, 금리선 아래 유지

    ds = [
        {"label":"국고채(3년) 민평 (좌)","data":[chart[d]["국고채"] for d in dates],
         "type":"line","borderColor":"#2563eb","backgroundColor":"transparent",
         "borderWidth":2,"pointRadius":2,"pointHoverRadius":6,"tension":0.3,"yAxisID":"y","order":1},
        {"label":"한전채(3년) 민평 (좌)","data":[chart[d]["한전채"] for d in dates],
         "type":"line","borderColor":"#f97316","backgroundColor":"transparent",
         "borderWidth":2,"pointRadius":2,"pointHoverRadius":6,"tension":0.3,"yAxisID":"y","order":2},
        {"label":"스프레드(한전-국고) (우)","data":spreads,
         "type":"line","fill":"start","borderColor":"rgba(20,184,166,0.9)",
         "backgroundColor":"rgba(20,184,166,0.12)","borderWidth":1.5,
         "pointRadius":1.5,"pointHoverRadius":5,"tension":0.3,"yAxisID":"y2","order":3},
        {"label":"전력채 발행금리 (좌)","data":[kepco_rate_by_date.get(d) for d in dates] if kepco_rate_by_date else [None]*len(dates),
         "type":"bar",
         "backgroundColor":"rgba(249,115,22,0.28)","borderColor":"rgba(249,115,22,0.75)",
         "borderWidth":1.5,
         "borderRadius":{"topLeft":4,"topRight":4,"bottomLeft":0,"bottomRight":0},
         "maxBarThickness":18,"yAxisID":"y","order":5},
        {"label":"국고채 3년 발행금리 (좌)","data":[ktb_rate_by_date.get(d) for d in dates] if ktb_rate_by_date else [None]*len(dates),
         "type":"bar",
         "backgroundColor":"rgba(99,102,241,0.28)","borderColor":"rgba(99,102,241,0.75)",
         "borderWidth":1.5,
         "borderRadius":{"topLeft":4,"topRight":4,"bottomLeft":0,"bottomRight":0},
         "maxBarThickness":18,"yAxisID":"y","order":6},
    ]
    return (json.dumps(labels, ensure_ascii=False), json.dumps(ds, ensure_ascii=False),
            sprd_min, sprd_max, rate_min, rate_max)


def issue_row_html(r, show_minp=True):
    """발행실적 1행 HTML"""
    tenor = r["tenor"] or "–"
    # 만기 뱃지 색
    t = tenor
    if any(x in t for x in ["3년","2년6개월"]):
        bc = "badge-3y"
    elif any(x in t for x in ["5년","4년"]):
        bc = "badge-5y"
    else:
        bc = "badge-10y"

    amt_html  = f'{r["amount"]}억원'
    try:
        rate_html = f'{float(r["rate"]):.2f}%'
    except (ValueError, TypeError):
        rate_html = f'{r["rate"]}%' if r["rate"] else "–"

    if r["minp"] is not None:
        minp_html = (f'<span style="color:#0d9488;font-weight:600">{r["minp"]:.3f}%</span>'
                     f'<span style="font-size:.72rem;color:#94a3b8;margin-left:3px">({r["minp_date"]})</span>')
        try:
            diff = round(float(r["rate"]) - r["minp"], 3)
            if diff > 0:
                diff_html = f'<span style="color:#dc2626;font-weight:600">+{diff:.3f}%p</span>'
            elif diff < 0:
                diff_html = f'<span style="color:#2563eb;font-weight:600">{diff:.3f}%p</span>'
            else:
                diff_html = '<span style="color:#94a3b8">0.000%p</span>'
        except (ValueError, TypeError):
            diff_html = "–"
    else:
        minp_html = '<span style="color:#cbd5e1">–</span>'
        diff_html = '<span style="color:#cbd5e1">–</span>'

    return (f'<tr>'
            f'<td style="white-space:nowrap">{r["date"]}</td>'
            f'<td><strong>{r["org"]}</strong></td>'
            f'<td style="font-size:.81rem;color:#64748b;white-space:nowrap">{r["name"]}</td>'
            f'<td style="white-space:nowrap"><span class="badge {bc}">{tenor}</span></td>'
            f'<td style="white-space:nowrap">{amt_html}</td>'
            f'<td class="rate" style="white-space:nowrap">{rate_html}</td>'
            f'<td style="white-space:nowrap">{minp_html}</td>'
            f'<td style="white-space:nowrap">{diff_html}</td>'
            f'</tr>')


def today_section_html(issuances):
    """금일 발행현황 섹션 — 항상 오늘 날짜 표시"""
    today     = last_biz()
    yesterday = prev_biz(today)
    today_str = today.strftime("%Y-%m-%d")
    yest_str  = yesterday.strftime("%Y-%m-%d")
    section_date = today.strftime("%Y년 %m월 %d일")

    today_all = [r for r in issuances if r["date"] == today_str]
    has_today = len(today_all) > 0
    KST = timezone(timedelta(hours=9))
    is_afternoon = datetime.now(KST).hour >= 15

    if has_today:
        display_rows = today_all
        update_note  = ''
    elif is_afternoon:
        display_rows = []
        update_note  = ''
    else:
        display_rows = [r for r in issuances if r["date"] == yest_str]
        update_note  = '⏰ 금일 발행 데이터는 오후 3시 업데이트 예정 · 현재 전일({}) 기준'.format(yesterday.strftime("%m/%d"))

    kepco_rows  = [r for r in display_rows if r["is_kepco"]]
    others_rows = [r for r in display_rows if not r["is_kepco"]]

    def mini_table(rows, empty_msg):
        if not rows:
            return f'<p style="color:#94a3b8;font-size:.87rem;padding:14px 0">{empty_msg}</p>'
        thead = ('<thead><tr>'
                 '<th>발행일</th><th>발행기관</th><th>종목명</th>'
                 '<th>만기</th><th>발행금액</th><th>발행금리</th>'
                 '<th>전일 민평</th><th>발행-민평</th>'
                 '</tr></thead>')
        tbody = "\n".join(issue_row_html(r) for r in rows)
        return f'<div class="table-wrap"><table>{thead}<tbody>{tbody}</tbody></table></div>'

    kepco_html  = mini_table(kepco_rows,  "발행 없음")
    others_html = mini_table(others_rows, "발행 없음")

    note_html = f'<p style="font-size:.82rem;color:#64748b;margin-bottom:14px">{update_note}</p>' if update_note else ''
    return f"""
<section>
  <h2 style="border-left-color:#f97316">채권 발행현황</h2>
  {note_html}
  <div class="today-grid">
    <div>
      <h3 class="sub-h3" style="color:#f97316">⚡ 한국전력공사</h3>
      {kepco_html}
    </div>
    <div>
      <h3 class="sub-h3" style="color:#2563eb">🏛 타기관 공사채</h3>
      {others_html}
    </div>
  </div>
</section>"""


def recent_section_html(issuances):
    """최근 7일 전체 발행실적"""
    if not issuances:
        return '<tr><td colspan="8" style="text-align:center;color:#94a3b8;padding:20px">발행 내역 없음</td></tr>'
    return "\n".join(issue_row_html(r) for r in issuances)


STB_YEAREND = 5_570_000_000_000  # 단기사채 작년말 기준: 5.57조

def _stb_row(summary, prev_s, R, 조, diff_td, flow_td, ytd_r):
    """단기사채 행: 계획 셀에 작년말比 순증/순감 표시 (색상 없이, 우정렬)"""
    stb_curr = summary["단기사채"]
    stb_diff = stb_curr - STB_YEAREND
    stb_sign = "순증" if stb_diff >= 0 else "순감"
    stb_net_str = f'{stb_sign} {abs(stb_diff)/1e12:.2f}조'
    return (
        f'<tr>'
        f'<td style="padding-left:18px;color:#475569">단기사채</td>'
        f'<td style="background:#1a3a5c10;color:#94a3b8;text-align:right">–</td>'
        f'<td {R} style="background:#1a3a5c10;font-size:.84rem;white-space:nowrap">{stb_net_str}</td>'
        f'<td style="text-align:right;color:#94a3b8">–</td>'
        f'<td {R}>{조(stb_curr)}</td>'
        f'{diff_td("단기사채", True)}'
        f'</tr>'
    )


def debt_section_html(summary, prev_s, as_of, is_pm, ytd_borrow=None, ytd_repay=None):
    R = 'style="text-align:right;white-space:nowrap"'
    def 조(v): return f"{v/1e12:.2f}조원"
    def diff_td(key, light=False):
        if not prev_s: return f'<td {R} style="color:#94a3b8;text-align:right">–</td>'
        d = summary[key] - prev_s.get(key, summary[key])
        if d == 0: return f'<td {R} style="color:#94a3b8;text-align:right">–</td>'
        color = ("#fca5a5" if not light else "#dc2626") if d > 0 else ("#93c5fd" if not light else "#2563eb")
        sign  = "+" if d > 0 else ""
        return f'<td style="color:{color};font-weight:600;text-align:right;white-space:nowrap">{sign}{d/1e12:.2f}조</td>'

    # 조달계획(한도)
    PLAN = {
        "전력채": 13.7e12,
        "단기사채": None,
        "외화채권": 2.7e12,
        "중장기기업어음": 2.0e12,
        "은행차입": 2.6e12,
    }
    ytd_b = ytd_borrow or {}
    ytd_r = ytd_repay or {}

    def flow_td(amt):
        if not amt:
            return f'<td {R} style="color:#94a3b8">–</td>'
        return f'<td {R}>{조(amt)}</td>'

    def plan_td(cat):
        v = PLAN.get(cat)
        if v is None:
            return f'<td {R} style="color:#94a3b8">–</td>'
        return f'<td {R}>{조(v)}</td>'

    def row(cat, label):
        return (
            f'<tr><td style="padding-left:18px;color:#475569">{label}</td>'
            f'{plan_td(cat)}'
            f'{flow_td(ytd_b.get(cat))}'
            f'{flow_td(ytd_r.get(cat))}'
            f'<td {R}>{조(summary[cat])}</td>'
            f'{diff_td(cat, True)}'
            f'</tr>'
        )

    # Sums for subtotal/total rows
    bond_cats    = ["전력채", "단기사채", "외화채권"]
    nonbond_cats = ["중장기기업어음", "은행차입"]
    # Plan sums (None-excluded)
    bond_plan_sum    = sum(v for k, v in PLAN.items() if v is not None and k in bond_cats)
    nonbond_plan_sum = sum(v for k, v in PLAN.items() if v is not None and k in nonbond_cats)
    total_plan_sum   = bond_plan_sum + nonbond_plan_sum
    bond_b_sum    = sum(ytd_b.get(k, 0) for k in bond_cats)
    nonbond_b_sum = sum(ytd_b.get(k, 0) for k in nonbond_cats)
    total_b_sum   = sum(ytd_b.values()) if ytd_b else 0
    bond_r_sum    = sum(ytd_r.get(k, 0) for k in bond_cats)
    nonbond_r_sum = sum(ytd_r.get(k, 0) for k in nonbond_cats)
    total_r_sum   = sum(ytd_r.values()) if ytd_r else 0

    rows = (
        f'<tr style="background:#eef2ff"><td colspan="6" style="font-weight:700;color:#3730a3;font-size:.82rem;padding:7px 12px">📌 사채 (전력채 · 단기사채 · 외화채권)</td></tr>'
        + row("전력채", "전력채")
        + _stb_row(summary, prev_s, R, 조, diff_td, flow_td, ytd_r)
        + row("외화채권", "외화채권")
        + (f'<tr style="background:#f1f5f9;font-weight:700"><td>사채 소계</td>'
           f'<td {R}>{조(bond_plan_sum)}</td>'
           f'<td {R}>{조(bond_b_sum) if bond_b_sum else "–"}</td>'
           f'<td {R}>{조(bond_r_sum) if bond_r_sum else "–"}</td>'
           f'<td {R}>{조(summary["사채"])}</td>'
           f'{diff_td("사채", True)}</tr>')
        + f'<tr style="background:#f0fdf4"><td colspan="6" style="font-weight:700;color:#166534;font-size:.82rem;padding:7px 12px">📌 사채외 (중장기기업어음 · 은행차입 · 기타)</td></tr>'
        + row("중장기기업어음", "중장기기업어음")
        + row("은행차입", "은행차입")
        + (f'<tr style="background:#f1f5f9;font-weight:700"><td>사채외 소계</td>'
           f'<td {R}>{조(nonbond_plan_sum)}</td>'
           f'<td {R}>{조(nonbond_b_sum) if nonbond_b_sum else "–"}</td>'
           f'<td {R}>{조(nonbond_r_sum) if nonbond_r_sum else "–"}</td>'
           f'<td {R}>{조(summary["사채외"])}</td>'
           f'{diff_td("사채외", True)}</tr>')
        + (f'<tr style="background:#0f2a4a;color:#fff"><td style="font-weight:700">총 차입금</td>'
           f'<td style="font-weight:700;text-align:right;white-space:nowrap">{조(total_plan_sum)}</td>'
           f'<td style="font-weight:700;text-align:right;white-space:nowrap">{조(total_b_sum) if total_b_sum else "–"}</td>'
           f'<td style="font-weight:700;text-align:right;white-space:nowrap">{조(total_r_sum) if total_r_sum else "–"}</td>'
           f'<td style="font-weight:700;font-size:1rem;text-align:right;white-space:nowrap">{조(summary["합계"])}</td>'
           f'{diff_td("합계")}</tr>')
    )
    note = "" if is_pm else "⏰ 전일 현황 기준 · 당일 발행 반영은 오후 4시 업데이트 예정"
    note_html = f'<p style="font-size:.82rem;color:#64748b;margin-bottom:14px">{note}</p>' if note else ""
    return f"""
<section>
  <h2 style="border-left-color:#6366f1">차입금 현황</h2>
  {note_html}
  <div class="table-wrap" style="max-width:800px">
    <table>
      <thead>
        <tr style="background:#0f2a4a;color:#fff">
          <th>구분</th>
          <th style="text-align:right;background:#1a3a5c">계획(한도)</th>
          <th style="text-align:right;background:#1a3a5c">차입(올해)</th>
          <th style="text-align:right">상환(올해)</th>
          <th style="text-align:right">잔액</th>
          <th style="text-align:right">전일비</th>
        </tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>"""


def market_news_section_html(us_rates, analysis):
    """금융시장 동향 섹션 HTML.
    구성: 미국 금리 수치(항상) → [의미 있을 때만] 야간선물 | 이슈·배경 | 국내 영향
    """
    if not us_rates and not analysis:
        return ""

    # ── 상단 컬러 배지 금리 수치 (항상 표시) ────────────────────────
    rate_parts = []
    for tenor in ["2Y", "10Y", "30Y"]:
        if tenor in us_rates:
            r     = us_rates[tenor]
            sign  = "▲" if r["chg_bps"] > 0 else ("▼" if r["chg_bps"] < 0 else "–")
            color = "#dc2626" if r["chg_bps"] > 0 else ("#2563eb" if r["chg_bps"] < 0 else "#94a3b8")
            rate_parts.append(
                f'<span style="font-size:.78rem;color:#64748b">{tenor}</span> '
                f'<strong style="color:{color}">{r["rate"]:.3f}%</strong>'
                f'<span style="color:{color};font-size:.75rem"> {sign}{abs(r["chg_bps"]):.1f}bp</span>'
            )
    rate_line = "&nbsp;&nbsp;|&nbsp;&nbsp;".join(rate_parts)

    line_us         = analysis.get("line_us",      "")
    line_night      = analysis.get("line_night",   "")
    nf_headline     = analysis.get("nf_headline",  "")
    line_event      = analysis.get("line_event",   "")
    line_impact     = analysis.get("line_impact",  "")
    is_significant  = analysis.get("is_significant", False)
    chg_10          = analysis.get("chg_10", 0)

    # 색상: 금리 상승(빨강) / 하락(파랑)
    up_col  = "#dc2626"
    dn_col  = "#2563eb"
    ne_col  = "#475569"
    nf_color    = up_col if chg_10 > 2 else (dn_col if chg_10 < -2 else ne_col)
    imp_color   = up_col if chg_10 >= 5 else (dn_col if chg_10 <= -5 else ne_col)

    nf_sub = (
        f'<div style="font-size:.76rem;color:{nf_color};margin-top:2px;font-style:italic">'
        f'{_html.escape(nf_headline)}</div>'
    ) if nf_headline else ""

    def _row(tag, bg, text_color, content, border=True, extra=""):
        bdr = "border-bottom:1px solid #f1f5f9;" if border else ""
        return (
            f'<div style="display:flex;gap:8px;padding:9px 0;{bdr}align-items:flex-start">'
            f'<span style="font-size:.7rem;font-weight:700;color:#fff;background:{bg};'
            f'border-radius:3px;padding:1px 6px;white-space:nowrap;margin-top:2px">{tag}</span>'
            f'<div style="font-size:.84rem;color:{text_color};line-height:1.6">{content}{extra}</div>'
            f'</div>'
        )

    body_rows = ""
    # 미국 국채금리 수치 (항상)
    if line_us:
        body_rows += _row("미국국채", "#0369a1", "#0c4a6e", _html.escape(line_us))
    # 야간선물 항상 표시 (기사 없으면 플레이스홀더)
    night_content = _html.escape(line_night) if line_night else "야간 국채선물 마감 기사 없음"
    body_rows += _row("야간선물", "#92400e", "#78350f",
                      night_content, extra=nf_sub if line_night else "")
    # 이슈·배경 (헤드라인 수집되면 항상 표시)
    if line_event:
        body_rows += _row("이슈·배경", "#334155", "#1e293b", line_event)  # already HTML
    # 국내 채권시장·조달금리 영향 (의미 있는 변동일 때만)
    has_impact_row = is_significant and line_impact
    if has_impact_row:
        body_rows += _row("국내 영향", imp_color, "#1e293b",
                          _html.escape(line_impact), border=False)

    main_block = (
        f'<div style="background:#fff;border:1px solid #e2e8f0;border-radius:8px;'
        f'padding:0 14px;margin-bottom:12px">'
        f'<div style="padding:9px 0 7px;border-bottom:1px solid #f1f5f9;'
        f'font-size:.8rem;color:#64748b">'
        f'📊 미국 국채금리(전일 종가) &nbsp; {rate_line}</div>'
        f'{body_rows}</div>'
    )

    # ── 국내 채권 뉴스 ────────────────────────────────────────────────
    featured_kr = analysis.get("featured_kr", [])
    if featured_kr:
        kr_rows = ""
        for title, source in featured_kr:
            src_span = (f'<span style="color:#94a3b8;font-size:.75rem"> {_html.escape(source)}</span>'
                        if source else "")
            kr_rows += (
                f'<div style="padding:5px 0;border-bottom:1px solid #f1f5f9;'
                f'font-size:.83rem;color:#1e293b;line-height:1.5">'
                f'🇰🇷 {_html.escape(title)}{src_span}</div>'
            )
        kr_news_block = (
            f'<div style="background:#fff;border-radius:8px;border:1px solid #e2e8f0;padding:10px 14px">'
            f'<div style="font-size:.75rem;font-weight:700;color:#334155;margin-bottom:6px">📰 국내 채권시장 뉴스</div>'
            f'{kr_rows}</div>'
        )
    else:
        kr_news_block = ""

    return f"""
<section>
  <h2 style="border-left-color:#0d9488">금융시장 동향</h2>
  {main_block}
  {kr_news_block}
</section>"""


def kepco_yearend_2026_tab_html() -> str:
    """재무처 주요통계 탭 HTML — '26 연간(연말) 주요 통계 (연결/별도) — 수치 업데이트 대기"""
    # ── 수치 업데이트 영역 (여기만 수정) ────────────────────────────────
    BASE_DATE = "2026.12.31."
    DATA_READY = False   # True로 바꾸면 실제 수치 표시, False면 "집계 중" 표시

    # 형식: (연결값, 연결_전년동기비%, 별도값, 별도_전년동기비%)
    # 손익지표 (단위: 조원)
    매출액        = ( 0.0, 0.0,   0.0, 0.0)
    영업이익       = ( 0.0, 0.0,   0.0, 0.0)
    순이익         = ( 0.0, 0.0,   0.0, 0.0)
    영업이익률     = ( 0.0, 0.0,   0.0, 0.0)
    이자비용       = ( 0.0, 0.0,   0.0, 0.0)
    순이익률       = ( 0.0, 0.0,   0.0, 0.0)

    # 재무지표 (단위: 조원)
    총자산         = ( 0.0, 0.0,   0.0, 0.0)
    총부채         = ( 0.0, 0.0,   0.0, 0.0)
    자기자본       = ( 0.0, 0.0,   0.0, 0.0)
    부채비율       = ( 0.0, 0.0,   0.0, 0.0)
    이자보상배율   = ( 0.0, 0.0,   0.0, 0.0)
    빈항목         = ( 0.0, 0.0,   0.0, 0.0)

    # 차입금 현황 (별도 기준)
    사채배수   = 0.0
    사채잔액   = 0.0
    차입금잔액 = 0.0
    조달액     = 0.0
    상환액     = 0.0
    조달금리   = 0.0

    # 연도별 추이 차트 데이터 (2022~2026 연간, 별도 기준)
    CHART_YEARS = ["2022", "2023", "2024", "2025", "2026"]
    CH_매출액     = [74.0,  86.9, 84.2, 79.8,  0.0]
    CH_영업이익   = [-13.7, -31.4,  2.0,  1.4,  0.0]
    CH_순이익     = [-24.4, -14.1,  3.8,  2.0,  0.0]
    CH_이자비용   = [  1.4,   1.9,  2.1,  2.0,  0.0]
    CH_사채차입금 = [ 95.2, 102.4,105.7,103.1,  0.0]
    CH_조달금리   = [  3.92,  4.78, 4.82, 4.55,  0.0]
    # ── 수치 업데이트 영역 끝 ────────────────────────────────────────────

    # 집계 중일 때 overlay 표시
    if not DATA_READY:
        return f"""
<div style="background:#f8fafc;min-height:400px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:20px;padding:60px 24px;text-align:center">
  <div style="font-size:2.5rem">📋</div>
  <div style="font-size:1.3rem;font-weight:800;color:#0f2a4a">2026년 연간 결산 집계 중</div>
  <div style="font-size:.9rem;color:#64748b;max-width:400px;line-height:1.7">
    2026년 12월 31일 기준 재무 데이터를 준비 중입니다.<br>
    연말 차입금 내역이 확정되는 대로 업데이트됩니다.
  </div>
  <div style="background:#dbeafe;border-radius:12px;padding:12px 24px;font-size:.82rem;color:#1d4ed8;font-weight:600">
    기준일: {BASE_DATE}
  </div>
</div>"""

    def yoy_html(yoy, reverse=False):
        if yoy == 0.0:
            return '<span class="fs-yoy fs-yoy-flat">— %</span>'
        pos_color = "green" if reverse else "red"
        neg_color = "red" if reverse else "blue"
        cls = f"fs-yoy fs-yoy-{pos_color if yoy > 0 else neg_color}"
        arrow = "▲" if yoy > 0 else "▼"
        return f'<span class="{cls}">{arrow} {abs(yoy):.1f}%</span>'

    def kpi_card(label, val, yoy, unit="조", fmt=".1f", pct=False, reverse=False):
        u = "%" if pct else unit
        return f"""<div class="fs-card">
  <div class="fs-card-label">{label}</div>
  <div class="fs-card-val">{val:{fmt}}<span class="fs-card-unit">{u}</span></div>
  <div class="fs-card-yoy">{yoy_html(yoy, reverse)}</div>
</div>"""

    def flow_kpi(label, val, unit="조", fmt=".1f", highlight=False):
        cls = "fs-flow-card fs-flow-card-hl" if highlight else "fs-flow-card"
        return f"""<div class="{cls}">
  <div class="fs-flow-label">{label}</div>
  <div class="fs-flow-val">{val:{fmt}}<span class="fs-flow-unit">{unit}</span></div>
</div>"""

    return f"<!-- 2026 연말 수치 업데이트 후 여기에 표시 -->"


def kepco_stats_tab_html() -> str:
    """재무처 주요통계 탭 HTML — '26 상반기 주요 통계 (연결/별도)"""
    # ── 수치 업데이트 영역 (여기만 수정) ────────────────────────────────
    BASE_DATE = "2026.6.30."

    # 형식: (연결값, 연결_전년동기비%, 별도값, 별도_전년동기비%)
    # 손익지표 (단위: 조원)
    매출액        = (46.3, 0.0,  45.0, 0.0)
    영업이익       = ( 4.9, 0.0,   2.1, 0.0)
    순이익         = ( 2.8, 0.0,   2.9, 0.0)
    영업이익률     = (10.6, 0.0,   4.7, 0.0)   # 단위: %
    이자비용       = ( 2.1, 0.0,   1.2, 0.0)
    순이익률       = ( 6.0, 0.0,   6.4, 0.0)   # 단위: %

    # 재무지표 (단위: 조원)
    총자산         = (262.6, 0.0,  146.7, 0.0)
    총부채         = (210.7, 0.0,  118.3, 0.0)
    자기자본       = ( 51.8, 0.0,   28.4, 0.0)
    부채비율       = (406.4, 0.0,  415.8, 0.0)   # 단위: %
    이자보상배율   = (  2.4, 0.0,    1.8, 0.0)   # 단위: 배
    빈항목         = (  0.0, 0.0,    0.0, 0.0)   # 추후 항목명 결정

    # 차입금 현황 (별도 기준, 연결/별도 구분 없음)
    사채배수   = 2.9     # 배
    사채잔액   = 71.5    # 조원
    차입금잔액 = 83.9    # 조원
    조달액     =  9.8    # 조원
    상환액     = 10.5    # 조원
    조달금리   =  3.350  # %

    # 연도별 추이 차트 데이터 (2022~2025 연간 + '26상, 별도 기준)
    CHART_YEARS = ["2022", "2023", "2024", "2025", "'26상"]
    CH_매출액     = [74.0,  86.9, 84.2, 79.8, 45.0]
    CH_영업이익   = [-13.7, -31.4,  2.0,  1.4,  2.1]
    CH_순이익     = [-24.4, -14.1,  3.8,  2.0,  2.9]
    CH_이자비용   = [  1.4,   1.9,  2.1,  2.0,  1.2]
    CH_사채차입금 = [ 95.2, 102.4,105.7,103.1, 83.9]
    CH_조달금리   = [  3.92,  4.78, 4.82, 4.55, 3.35]
    # ── 수치 업데이트 영역 끝 ────────────────────────────────────────────

    def yoy_html(yoy, reverse=False):
        if yoy == 0.0:
            return '<span class="fs-yoy fs-yoy-flat">— %</span>'
        pos_color = "green" if reverse else "red"
        neg_color = "red" if reverse else "blue"
        cls = f"fs-yoy fs-yoy-{pos_color if yoy > 0 else neg_color}"
        arrow = "▲" if yoy > 0 else "▼"
        return f'<span class="{cls}">{arrow} {abs(yoy):.1f}%</span>'

    def kpi_card(label, val, yoy, unit="조", fmt=".1f", pct=False, reverse=False):
        u = "%" if pct else unit
        return f"""<div class="fs-card">
  <div class="fs-card-label">{label}</div>
  <div class="fs-card-val">{val:{fmt}}<span class="fs-card-unit">{u}</span></div>
  <div class="fs-card-yoy">{yoy_html(yoy, reverse)}</div>
</div>"""

    def flow_kpi(label, val, unit="조", fmt=".1f", highlight=False):
        cls = "fs-flow-card fs-flow-card-hl" if highlight else "fs-flow-card"
        return f"""<div class="{cls}">
  <div class="fs-flow-label">{label}</div>
  <div class="fs-flow-val">{val:{fmt}}<span class="fs-flow-unit">{unit}</span></div>
</div>"""

    def kpi_section(title, icon, items):
        c_cards = "".join(kpi_card(lbl, cv, cy, **kw) for lbl,cv,cy,bv,by,kw in items)
        b_cards = "".join(kpi_card(lbl, bv, by, **kw) for lbl,cv,cy,bv,by,kw in items)
        return f"""<div class="fs-section-block">
  <div class="fs-section-title">{icon} {title}</div>
  <div class="fs-lr">
    <div class="fs-col fs-col-b">
      <div class="fs-col-hd fs-col-hd-b">별도</div>
      <div class="fs-kpi-grid">{b_cards}</div>
    </div>
    <div class="fs-col fs-col-c">
      <div class="fs-col-hd fs-col-hd-c">연결</div>
      <div class="fs-kpi-grid">{c_cards}</div>
    </div>
  </div>
</div>"""

    손익_items = [
        ("매출액",      매출액[0],      매출액[1],      매출액[2],      매출액[3],      dict(reverse=True)),
        ("영업이익",    영업이익[0],    영업이익[1],    영업이익[2],    영업이익[3],    dict(reverse=True)),
        ("순이익",      순이익[0],      순이익[1],      순이익[2],      순이익[3],      dict(reverse=True)),
        ("영업이익률",  영업이익률[0],  영업이익률[1],  영업이익률[2],  영업이익률[3],  dict(pct=True, fmt=".2f", reverse=True)),
        ("이자비용",    이자비용[0],    이자비용[1],    이자비용[2],    이자비용[3],    dict()),
        ("순이익률",    순이익률[0],    순이익률[1],    순이익률[2],    순이익률[3],    dict(pct=True, fmt=".2f", reverse=True)),
    ]
    재무_items = [
        ("총자산",       총자산[0],       총자산[1],       총자산[2],       총자산[3],       dict()),
        ("총부채",       총부채[0],       총부채[1],       총부채[2],       총부채[3],       dict()),
        ("자기자본",     자기자본[0],     자기자본[1],     자기자본[2],     자기자본[3],     dict(reverse=True)),
        ("부채비율",     부채비율[0],     부채비율[1],     부채비율[2],     부채비율[3],     dict(pct=True, fmt=".1f")),
        ("이자보상배율", 이자보상배율[0], 이자보상배율[1], 이자보상배율[2], 이자보상배율[3], dict(unit="배", fmt=".2f", reverse=True)),
        ("–",            빈항목[0],       빈항목[1],       빈항목[2],       빈항목[3],       dict()),
    ]

    return f"""
<style>
/* ── 재무처 탭 전용 스타일 ───────────────────────────── */
.fs-hero{{background:linear-gradient(135deg,#0f2a4a 0%,#1e40af 60%,#1d4ed8 100%);padding:28px 32px 22px;color:#fff;position:relative;overflow:hidden}}
.fs-hero::after{{content:'';position:absolute;right:-40px;top:-40px;width:200px;height:200px;background:rgba(255,255,255,.04);border-radius:50%}}
.fs-hero-title{{font-size:1.5rem;font-weight:800;letter-spacing:-.5px;line-height:1.2}}
.fs-hero-sub{{font-size:.8rem;opacity:.6;margin-top:6px}}
.fs-hero-badges{{display:flex;gap:8px;margin-top:14px;flex-wrap:wrap}}
.fs-hero-badge{{background:rgba(255,255,255,.15);border:1px solid rgba(255,255,255,.25);border-radius:20px;padding:4px 12px;font-size:.72rem;font-weight:600;backdrop-filter:blur(4px)}}
.fs-wrap{{padding:20px 24px}}
.fs-section-block{{margin-bottom:28px}}
.fs-section-title{{font-size:.9rem;font-weight:800;color:#0f2a4a;padding:0 0 12px 14px;border-left:5px solid #2563eb;margin-bottom:14px;letter-spacing:-.2px}}
.fs-lr{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
.fs-col{{border-radius:14px;padding:16px;overflow:hidden}}
.fs-col-c{{background:linear-gradient(145deg,#eff6ff,#dbeafe)}}
.fs-col-b{{background:linear-gradient(145deg,#f8fafc,#f1f5f9)}}
.fs-col-hd{{font-size:.78rem;font-weight:800;letter-spacing:.8px;padding:7px 14px;border-radius:8px;margin-bottom:12px;display:inline-block}}
.fs-col-hd-c{{background:linear-gradient(90deg,#1d4ed8,#3b82f6);color:#fff}}
.fs-col-hd-b{{background:linear-gradient(90deg,#334155,#64748b);color:#fff}}
.fs-kpi-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}}
.fs-card{{background:#fff;border-radius:10px;padding:13px 12px;box-shadow:0 2px 8px rgba(15,42,74,.1);border-top:3px solid #2563eb;transition:transform .12s,box-shadow .12s}}
.fs-col-b .fs-card{{border-top-color:#64748b}}
.fs-card:hover{{transform:translateY(-2px);box-shadow:0 6px 16px rgba(15,42,74,.14)}}
.fs-card-label{{font-size:.68rem;font-weight:600;color:#64748b;margin-bottom:5px;letter-spacing:.2px}}
.fs-card-val{{font-size:1.35rem;font-weight:800;color:#0f2a4a;line-height:1.1}}
.fs-card-unit{{font-size:.68rem;color:#94a3b8;font-weight:400;margin-left:3px}}
.fs-card-yoy{{margin-top:5px;min-height:16px}}
.fs-yoy{{font-size:.72rem;font-weight:700;padding:2px 6px;border-radius:4px}}
.fs-yoy-green{{color:#15803d;background:#dcfce7}}
.fs-yoy-red{{color:#dc2626;background:#fee2e2}}
.fs-yoy-blue{{color:#1d4ed8;background:#dbeafe}}
.fs-yoy-flat{{color:#94a3b8;background:transparent}}
.fs-flow-grid{{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}}
.fs-flow-card{{background:#fff;border-radius:12px;padding:16px 12px;box-shadow:0 2px 8px rgba(15,42,74,.08);text-align:center;border-bottom:3px solid #e2e8f0}}
.fs-flow-card-hl{{border-bottom-color:#1d4ed8;background:linear-gradient(145deg,#eff6ff,#fff)}}
.fs-flow-label{{font-size:.7rem;color:#64748b;font-weight:600;margin-bottom:8px;letter-spacing:.2px}}
.fs-flow-val{{font-size:1.25rem;font-weight:800;color:#0f2a4a}}
.fs-flow-card-hl .fs-flow-val{{color:#1d4ed8}}
.fs-flow-unit{{font-size:.72rem;color:#94a3b8;font-weight:400;margin-left:3px}}
.fs-chart-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}}
/* 모바일 */
@media(max-width:900px){{
  .fs-lr{{grid-template-columns:1fr}}
  .fs-hero{{padding:20px 20px 16px}}
  .fs-wrap{{padding:16px}}
}}
@media(max-width:600px){{
  .fs-kpi-grid{{grid-template-columns:repeat(2,1fr)}}
  .fs-flow-grid{{grid-template-columns:repeat(3,1fr)}}
  .fs-chart-grid{{grid-template-columns:1fr}}
  .fs-hero-title{{font-size:1.2rem}}
  .fs-card-val{{font-size:1.15rem}}
  .fs-wrap{{padding:12px}}
  .fs-col{{padding:12px}}
}}
</style>

<div class="fs-hero">
  <div class="fs-hero-title">'26 상반기 주요 재무통계</div>
  <div class="fs-hero-sub">기준일 {BASE_DATE} · 단위 조원 · %</div>
  <div class="fs-hero-badges">
    <span class="fs-hero-badge">연결 기준</span>
    <span class="fs-hero-badge">별도 기준</span>
    <span class="fs-hero-badge">한국전력공사</span>
  </div>
</div>

<div class="fs-wrap">
  {kpi_section("손익지표", "📈", 손익_items)}
  {kpi_section("재무지표", "🏦", 재무_items)}

  <div class="fs-section-block">
    <div class="fs-section-title" style="border-left-color:#7c3aed">💳 차입금 현황 <span style="font-size:.75rem;font-weight:400;color:#94a3b8">(별도 기준)</span></div>
    <div class="fs-flow-grid">
      {flow_kpi("사채배수", 사채배수, unit="배", fmt=".1f")}
      {flow_kpi("사채잔액", 사채잔액)}
      {flow_kpi("차입금잔액", 차입금잔액)}
      {flow_kpi("조달액", 조달액)}
      {flow_kpi("상환액", 상환액)}
      {flow_kpi("조달금리", 조달금리, unit="%", fmt=".3f", highlight=True)}
    </div>
  </div>

  <div class="fs-section-block">
    <div class="fs-section-title" style="border-left-color:#f59e0b">📊 연도별 주요 통계 <span style="font-size:.75rem;font-weight:400;color:#94a3b8">(별도 기준)</span></div>
    <div class="fs-chart-grid">
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">매출액 <span style="font-weight:400">(조원)</span></div><canvas id="sc1" style="max-height:180px"></canvas></div>
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">영업이익 <span style="font-weight:400">(조원)</span></div><canvas id="sc2" style="max-height:180px"></canvas></div>
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">순이익 <span style="font-weight:400">(조원)</span></div><canvas id="sc3" style="max-height:180px"></canvas></div>
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">이자비용 <span style="font-weight:400">(조원)</span></div><canvas id="sc4" style="max-height:180px"></canvas></div>
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">사채/차입금 <span style="font-weight:400">(조원)</span></div><canvas id="sc5" style="max-height:180px"></canvas></div>
      <div class="chart-box"><div style="font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:600">조달금리 <span style="font-weight:400">(%)</span></div><canvas id="sc6" style="max-height:180px"></canvas></div>
    </div>
  </div>
</div>

<script>
(function() {{
  var dl = (typeof ChartDataLabels !== 'undefined') ? [ChartDataLabels] : [];
  var yrs = {json.dumps(CHART_YEARS)};
  var negBarClr = function(data) {{
    return data.map(function(v,i) {{
      if(i===data.length-1) return 'rgba(251,146,60,0.85)';
      return v>=0 ? 'rgba(37,99,235,0.8)' : 'rgba(220,38,38,0.75)';
    }});
  }};
  var dlBar = {{
    display:true,
    anchor:function(ctx){{return ctx.dataset.data[ctx.dataIndex]>=0?'end':'start';}},
    align:function(ctx){{return ctx.dataset.data[ctx.dataIndex]>=0?'top':'bottom';}},
    formatter:function(v){{return v===0?'':v.toFixed(1);}},
    font:{{size:9,weight:'700'}},
    color:function(ctx){{
      var v=ctx.dataset.data[ctx.dataIndex];
      return v<0?'#dc2626':(ctx.dataIndex===ctx.dataset.data.length-1?'#ea580c':'#1d4ed8');
    }},
    offset:2
  }};
  var dlLine = {{
    display:true, anchor:'end', align:'top',
    formatter:function(v){{return v===0?'':v.toFixed(2);}},
    font:{{size:9,weight:'700'}}, color:'#475569', offset:4
  }};
  var baseOpts = {{
    responsive:true, maintainAspectRatio:true,
    layout:{{padding:{{top:18}}}},
    plugins:{{legend:{{display:false}},tooltip:{{callbacks:{{label:function(c){{return c.parsed.y.toFixed(2);}}}}}}}},
    scales:{{
      x:{{ticks:{{font:{{size:9}},color:'#94a3b8'}},grid:{{display:false}}}},
      y:{{ticks:{{font:{{size:9}},color:'#94a3b8'}},grid:{{color:'#f1f5f9'}}}}
    }}
  }};
  function optsBar(){{return Object.assign({{}},baseOpts,{{plugins:Object.assign({{}},baseOpts.plugins,{{datalabels:dlBar}})}});}}
  function optsLine(){{return Object.assign({{}},baseOpts,{{plugins:Object.assign({{}},baseOpts.plugins,{{datalabels:dlLine}})}});}}
  function mkBar(id,data){{new Chart(document.getElementById(id),{{type:'bar',plugins:dl,data:{{labels:yrs,datasets:[{{data:data,backgroundColor:negBarClr(data),borderRadius:4}}]}},options:optsBar()}});}}
  function mkLine(id,data,color){{color=color||'#1d4ed8';new Chart(document.getElementById(id),{{type:'line',plugins:dl,data:{{labels:yrs,datasets:[{{data:data,borderColor:color,backgroundColor:color+'22',fill:true,tension:.35,pointRadius:4,pointBackgroundColor:color,borderWidth:2}}]}},options:optsLine()}});}}
  function mkBarGreen(id,data){{new Chart(document.getElementById(id),{{type:'bar',plugins:dl,data:{{labels:yrs,datasets:[{{data:data,backgroundColor:data.map(function(v,i){{return i===data.length-1?'rgba(251,146,60,0.85)':'rgba(13,148,136,0.8)'}}),borderRadius:4}}]}},options:optsBar()}});}}
  if(document.getElementById('sc1')){{
    mkBar('sc1',{json.dumps(CH_매출액)});
    mkBar('sc2',{json.dumps(CH_영업이익)});
    mkBar('sc3',{json.dumps(CH_순이익)});
    mkLine('sc4',{json.dumps(CH_이자비용)},'#dc2626');
    mkBarGreen('sc5',{json.dumps(CH_사채차입금)});
    mkLine('sc6',{json.dumps(CH_조달금리)});
  }}
}})();
</script>"""


def generate_html(chart, latest, issuances, debt_summary=None, debt_prev=None, debt_as_of=None, debt_is_pm=False, issu_stats=None, kepco_rate_by_date=None, kepco_amt_by_date=None, ktb_rate_by_date=None, ktb_amt_by_date=None, ytd_borrow=None, ytd_repay=None, us_rates=None, market_news=None):
    today_str = date.today().strftime("%Y년 %m월 %d일")
    latest_dt = latest.get("날짜","–")
    ktb_v  = latest.get("국고채", 0)
    kep_v  = latest.get("한전채", 0)
    sprd_v = round(kep_v - ktb_v, 3) if ktb_v and kep_v else 0

    cards_html = ""
    for label, val, color, unit in [
        ("한전채(3년) 민평", kep_v,  "#f97316", "%"),
        ("국고채(3년) 민평", ktb_v,  "#2563eb", "%"),
        ("스프레드(한전-국고)", sprd_v, "#0d9488", "%p"),
    ]:
        cards_html += f"""
<div class="card" style="border-top:3px solid {color}">
  <div class="cn">{label}</div>
  <div class="cv" style="color:{color}">{val:.3f}<span class="pct">{unit}</span></div>
  <div class="cd">민평평균 · {latest_dt} 기준</div>
</div>"""

    # 전력채 발행금리: 인자로 받은 YTD KOFIA 데이터 우선, 없으면 빈 dict
    _rate     = kepco_rate_by_date or {}
    _amt      = kepco_amt_by_date  or {}
    _ktb_rate = ktb_rate_by_date   or {}
    _ktb_amt  = ktb_amt_by_date    or {}
    labels_json, datasets_json, sprd_min, sprd_max, rate_min, rate_max = build_chart_data(
        chart, _rate, _ktb_rate)
    kepco_amt_json = json.dumps(_amt, ensure_ascii=False)
    ktb_amt_json   = json.dumps(_ktb_amt, ensure_ascii=False)
    today_html  = today_section_html(issuances)
    recent_html = recent_section_html(issuances)
    debt_html   = debt_section_html(debt_summary, debt_prev, debt_as_of, debt_is_pm, ytd_borrow, ytd_repay) if debt_summary else ""
    news_html   = market_news_section_html(us_rates or {}, market_news or {})
    stats_html  = issu_stats_section_html(issu_stats) if issu_stats else ""

    THEAD = ('<thead><tr>'
             '<th>발행일</th><th>발행기관</th><th>종목명</th>'
             '<th>만기</th><th>발행금액</th><th>발행금리</th>'
             '<th>전일 민평</th><th>발행-민평</th>'
             '</tr></thead>')

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>채권 시장 모니터 — {today_str}</title>
<link rel="preconnect" href="https://fonts.googleapis.com"/>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;500;700&display=swap" rel="stylesheet"/>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js"></script>
<style>
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:'Noto Sans KR',sans-serif;background:#f0f4f8;color:#1e293b;min-height:100vh}}
a{{color:#2563eb;text-decoration:none}}a:hover{{text-decoration:underline}}
.top-nav{{background:linear-gradient(135deg,#0f2a4a 0%,#1d4ed8 100%);color:#fff;display:flex;align-items:stretch;justify-content:space-between;border-bottom:2px solid rgba(255,255,255,.12);position:sticky;top:0;z-index:100}}
.tab-bar{{display:flex;gap:0;align-items:stretch}}
.tab-btn{{background:transparent;border:none;border-bottom:4px solid transparent;color:rgba(255,255,255,.5);padding:18px 32px;font-size:1rem;font-weight:700;cursor:pointer;font-family:'Noto Sans KR',sans-serif;transition:all .15s;white-space:nowrap;letter-spacing:-.2px}}
.tab-btn:hover{{color:rgba(255,255,255,.85);background:rgba(255,255,255,.06)}}
.tab-active{{color:#fff!important;border-bottom-color:#60a5fa!important;background:rgba(255,255,255,.08)!important}}
.top-nav-meta{{display:flex;align-items:center;padding:0 28px;font-size:.78rem;opacity:.6}}
.sub{{font-size:.83rem;opacity:.75}}
main{{max-width:1400px;margin:0 auto;padding:28px 20px}}
section{{margin-bottom:40px}}
h2{{font-size:.98rem;font-weight:700;color:#0f2a4a;border-left:4px solid #2563eb;padding-left:10px;margin-bottom:16px}}
.sub-h3{{font-size:.88rem;font-weight:600;margin-bottom:10px;padding-left:4px}}
.cards{{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:4px}}
@media(max-width:640px){{.cards{{grid-template-columns:1fr}}}}
.card{{background:#fff;border-radius:14px;padding:22px 20px;box-shadow:0 2px 8px rgba(0,0,0,.08)}}
.cn{{font-size:.78rem;color:#64748b;margin-bottom:8px;font-weight:500}}
.cv{{font-size:2rem;font-weight:700}}
.pct{{font-size:1.1rem;font-weight:400;margin-left:2px}}
.cd{{font-size:.72rem;color:#94a3b8;margin-top:6px}}
.today-grid{{display:grid;grid-template-columns:1fr 1fr;gap:20px}}
@media(max-width:900px){{.today-grid{{grid-template-columns:1fr}}}}
.chart-box{{background:#fff;border-radius:14px;padding:24px 20px;box-shadow:0 2px 8px rgba(0,0,0,.08)}}
.note{{margin-top:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px 14px;font-size:.8rem;color:#475569;line-height:1.7}}
.table-wrap{{background:#fff;border-radius:12px;overflow-x:auto;box-shadow:0 1px 4px rgba(0,0,0,.07)}}
table{{width:100%;border-collapse:collapse;font-size:.85rem}}
thead tr{{background:#0f2a4a;color:#fff}}
thead th{{padding:11px 12px;font-weight:600;text-align:left;white-space:nowrap}}
tbody tr{{border-bottom:1px solid #f1f5f9;transition:background .12s}}
tbody tr:hover{{background:#f8fafc}}
tbody td{{padding:10px 12px;vertical-align:middle}}
td.rate{{font-family:'Courier New',monospace;font-size:.92rem;font-weight:700;color:#1d4ed8}}
.badge{{display:inline-block;padding:2px 9px;border-radius:20px;font-size:.73rem;font-weight:700}}
.badge-3y{{background:#dbeafe;color:#1d4ed8}}
.badge-5y{{background:#dcfce7;color:#15803d}}
.badge-10y{{background:#fce7f3;color:#be185d}}
footer{{text-align:center;padding:22px;font-size:.78rem;color:#94a3b8;line-height:1.9}}
</style>
</head>
<body>


<div class="top-nav">
  <div class="tab-bar">
    <button class="tab-btn tab-active" id="tab-btn-1" onclick="switchTab(1)">📊 채권시장모니터링</button>
    <button class="tab-btn" id="tab-btn-2" onclick="switchTab(2)">📋 재무처 주요통계('26상)</button>
    <button class="tab-btn" id="tab-btn-3" onclick="switchTab(3)">📋 재무처 주요통계('26연말)</button>
  </div>
  <div class="top-nav-meta">{today_str}</div>
</div>
<div id="tab-panel-1">
<main>

<section>
  <h2>직전 영업일 금리 요약</h2>
  <div class="cards">{cards_html}</div>
</section>

{debt_html}

{news_html}

{today_html}

{stats_html}

<section>
  <h2>국고채 3년 · 한전채 3년 · 스프레드 추이 (민평 기준)</h2>
  <div style="display:flex;align-items:center;gap:8px;margin-bottom:14px;flex-wrap:wrap">
    <span style="font-size:.78rem;color:#64748b;font-weight:500">기간</span>
    <button id="btnYtd" onclick="setRange(0)"
      style="padding:5px 16px;border-radius:20px;border:2px solid #2563eb;background:#2563eb;color:#fff;font-size:.8rem;cursor:pointer;font-weight:600;transition:all .15s">연초부터</button>
    <button id="btn4w" onclick="setRange(20)"
      style="padding:5px 16px;border-radius:20px;border:2px solid #cbd5e1;background:#fff;color:#64748b;font-size:.8rem;cursor:pointer;font-weight:600;transition:all .15s">최근 4주</button>
  </div>
  <div class="chart-box">
    <canvas id="yieldChart" style="max-height:440px"></canvas>
  </div>
  <div class="note">
    📌 KOFIA 채권평가 <strong>3사 평균</strong>(나이스피앤아이·한국자산평가·KIS자산평가) 기준 · 영업일만 표시 ·
    <a href="https://www.kofiabond.or.kr" target="_blank" rel="noopener">kofiabond.or.kr</a> 제공
  </div>
</section>

<section>
  <h2>최근 7일 공사채 발행실적 (한전 포함)</h2>
  <div class="table-wrap">
    <table>
      {THEAD}
      <tbody>{recent_html}</tbody>
    </table>
  </div>
  <div class="note">
    📌 전일 민평: 발행일 기준 전 영업일 KOFIA 3사 평균(나이스·한국자산평가·KIS) · 만기는 발행 시점 기준 ·
    <a href="https://www.kofiabond.or.kr" target="_blank">kofiabond.or.kr → 발행시장 → 발행정보종합</a>
  </div>
</section>

</main>
</div>
<div id="tab-panel-2" style="display:none">
{kepco_stats_tab_html()}
</div>
<div id="tab-panel-3" style="display:none">
{kepco_yearend_2026_tab_html()}
</div>
<footer>
  데이터: <a href="https://www.kofiabond.or.kr" target="_blank">금융투자협회 KOFIA</a> ·
  평일 오전 9시·오후 3시 자동 업데이트 · 마지막 생성: {today_str}
</footer>

<script>
const allLabels   = {labels_json};
const allDatasets = {datasets_json};
const RATE_MIN={rate_min}, RATE_MAX={rate_max};
const SPRD_MIN={sprd_min}, SPRD_MAX={sprd_max};
const kepcoAmt = {kepco_amt_json};
const ktbAmt   = {ktb_amt_json};
function switchTab(n) {{
  [1,2,3].forEach(i => {{
    document.getElementById('tab-panel-'+i).style.display = n===i ? '' : 'none';
    document.getElementById('tab-btn-'+i).className = 'tab-btn' + (n===i ? ' tab-active' : '');
  }});
}}

let activeRange = 0;

function calcAxes(datasets) {{
  const rates   = [...datasets[0].data, ...datasets[1].data].filter(v=>v!=null);
  const spreads = datasets[2].data.filter(v=>v!=null);
  const barRates = [...(datasets[3]?.data||[]), ...(datasets[4]?.data||[])].filter(v=>v!=null);
  const allRates = [...rates, ...barRates];
  const rMin = allRates.length ? Math.min(RATE_MIN, Math.round((Math.min(...allRates)-0.05)*100)/100) : RATE_MIN;
  const rMax = allRates.length ? Math.round((Math.max(...allRates)+0.15)*100)/100 : RATE_MAX;
  const rawSMax = spreads.length ? Math.round((Math.max(...spreads)*1.75)*100)/100 : SPRD_MAX;
  return {{ rMin, rMax, sMin: 0, sMax: Math.max(rawSMax, SPRD_MAX) }};
}}

function buildChartData(n) {{
  const sl = n === 0 ? allLabels.length : Math.min(n, allLabels.length);
  return {{
    labels:   allLabels.slice(-sl),
    datasets: allDatasets.map(ds => ({{...ds, data: ds.data.slice(-sl)}}))
  }};
}}

// 발행금리 라벨을 막대 위에 표시하는 플러그인
const issLabelPlugin = {{
  id: 'issLabel',
  afterDatasetsDraw(chart) {{
    [[3,'rgba(194,65,12,0.9)'],[4,'rgba(67,56,202,0.9)']].forEach(([dsIdx, color]) => {{
      const meta = chart.getDatasetMeta(dsIdx);
      if(!meta || meta.hidden) return;
      const ctx2 = chart.ctx;
      meta.data.forEach((bar, i) => {{
        const v = chart.data.datasets[dsIdx].data[i];
        if(v == null) return;
        ctx2.save();
        ctx2.font = "bold 10px 'Noto Sans KR',sans-serif";
        ctx2.fillStyle = color;
        ctx2.textAlign = 'center';
        ctx2.textBaseline = 'bottom';
        ctx2.fillText(v.toFixed(2)+'%', bar.x, bar.y - 3);
        ctx2.restore();
      }});
    }});
  }}
}};

const initData = buildChartData(0);
const initAxes = calcAxes(initData.datasets);

const yieldChart = new Chart(document.getElementById('yieldChart'), {{
  type:'line',
  data: initData,
  plugins: [issLabelPlugin],
  options:{{
    responsive:true,
    interaction:{{mode:'index',intersect:false}},
    plugins:{{
      legend:{{
        position:'top',
        labels:{{
          font:{{family:"'Noto Sans KR',sans-serif",size:12}},
          usePointStyle:true, padding:20,
          generateLabels(chart) {{
            const items = Chart.defaults.plugins.legend.labels.generateLabels(chart);
            items.forEach(item => {{
              if(item.datasetIndex === 3 || item.datasetIndex === 4) {{
                item.pointStyle = 'rect';
                item.rotation = 0;
              }}
            }});
            return items;
          }}
        }}
      }},
      tooltip:{{
        callbacks:{{
          label: ctx => {{
            if(ctx.datasetIndex===3) {{
              const rate = ctx.parsed.y;
              if(rate == null) return null;
              const lbl = ctx.chart.data.labels[ctx.dataIndex];
              const e = Object.entries(kepcoAmt).find(([k])=>k.slice(5).replace('-','/')=== lbl);
              const amtStr = e ? ` ${{e[1].toLocaleString()}}억원` : '';
              return ` ⚡ 전력채 발행금리: ${{rate.toFixed(3)}}%${{amtStr}}`;
            }}
            if(ctx.datasetIndex===4) {{
              const rate = ctx.parsed.y;
              if(rate == null) return null;
              const lbl = ctx.chart.data.labels[ctx.dataIndex];
              const e = Object.entries(ktbAmt).find(([k])=>k.slice(5).replace('-','/')=== lbl);
              const amtStr = e ? ` ${{e[1].toLocaleString()}}억원` : '';
              return ` 🏛 국고채 3년 발행금리: ${{rate.toFixed(3)}}%${{amtStr}}`;
            }}
            const unit = ctx.datasetIndex===2 ? '%p' : '%';
            return ` ${{ctx.dataset.label}}: ${{ctx.parsed.y.toFixed(3)}}${{unit}}`;
          }}
        }}
      }}
    }},
    scales:{{
      x:{{
        type:'category',
        grid:{{color:'rgba(241,245,249,0.7)'}},
        ticks:{{font:{{family:"'Noto Sans KR'",size:10}},maxRotation:0,autoSkip:true,maxTicksLimit:18}}
      }},
      y:{{
        position:'left',
        min: initAxes.rMin, max: initAxes.rMax,
        title:{{display:true,text:'금리 (%)',font:{{size:10}},color:'#94a3b8'}},
        grid:{{color:'rgba(241,245,249,0.7)'}},
        ticks:{{font:{{family:"'Noto Sans KR'",size:11}},callback:v=>v.toFixed(2)+'%'}}
      }},
      y2:{{
        position:'right',
        min: initAxes.sMin, max: initAxes.sMax,
        title:{{display:true,text:'스프레드 (%p)',font:{{size:10}},color:'#0d9488'}},
        ticks:{{font:{{family:"'Noto Sans KR'",size:10}},color:'#0d9488',callback:v=>v.toFixed(3)+'%p'}},
        grid:{{drawOnChartArea:false}}
      }}
    }}
  }}
}});

function setRange(n) {{
  activeRange = n;
  const d = buildChartData(n);
  const ax = calcAxes(d.datasets);
  yieldChart.data.labels   = d.labels;
  yieldChart.data.datasets = d.datasets;
  yieldChart.options.scales.y.min  = ax.rMin;
  yieldChart.options.scales.y.max  = ax.rMax;
  yieldChart.options.scales.y2.min = ax.sMin;
  yieldChart.options.scales.y2.max = ax.sMax;
  yieldChart.options.scales.x.ticks.maxTicksLimit = n===0 ? 18 : 12;
  yieldChart.update();
  const active = '#2563eb', inactive = '#fff', inactText = '#64748b', inactBrd = '#cbd5e1';
  ['btnYtd','btn4w'].forEach((id,i) => {{
    const on = (i===0 && n===0) || (i===1 && n===20);
    const el = document.getElementById(id);
    el.style.background  = on ? active  : inactive;
    el.style.color       = on ? '#fff'  : inactText;
    el.style.borderColor = on ? active  : inactBrd;
  }});
}}
</script>
</body>
</html>"""


# ── 메인 ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 52)
    print(f" 채권 시장 모니터 — {date.today()}")
    print("=" * 52)

    chart, latest    = collect_kofia_history()
    issuances        = collect_issuance(days=7)
    d_sum, d_prev, d_as_of, d_pm = collect_debt(issuances)
    ytd_borrow = calc_ytd_debt_flows(json.load(open(DEBT_FILE)))
    ytd_repay  = calc_ytd_repay()
    us_rates      = fetch_us_rates()
    # 국고채 전일비: KOFIA 캐시 최근 2일치 사용 (Stooq 대체)
    kr_bond = {}
    try:
        with open(CACHE_FILE, encoding="utf-8") as _f:
            _cache = json.load(_f)
        _dates = sorted(_cache.keys())
        if len(_dates) >= 2:
            _curr_r = _cache[_dates[-1]].get("국고채", 0)
            _prev_r = _cache[_dates[-2]].get("국고채", 0)
            if _curr_r and _prev_r:
                kr_bond = {
                    "rate":     _curr_r,
                    "chg_bps":  round((_curr_r - _prev_r) * 100, 1),
                    "date":     _dates[-1],
                }
                print(f"  국고채 10Y: {_curr_r}% (전일比 {kr_bond['chg_bps']:+.1f}bp)")
    except Exception as _e:
        print(f"  국고채 전일비 계산 실패: {_e}")
    all_headlines  = fetch_bond_news_all()
    night_futures  = fetch_night_futures()
    oil_price      = fetch_oil_price()
    market_news    = build_market_analysis(us_rates, all_headlines, kr_bond, night_futures, oil=oil_price)
    issu_stats    = collect_issu_stats()
    kepco_rates, kepco_amts = collect_kepco_rates_ytd()
    ktb_rates,   ktb_amts   = collect_ktb3y_rates_ytd()

    html = generate_html(chart, latest, issuances,
                         debt_summary=d_sum, debt_prev=d_prev,
                         debt_as_of=d_as_of, debt_is_pm=d_pm,
                         issu_stats=issu_stats,
                         kepco_rate_by_date=kepco_rates,
                         kepco_amt_by_date=kepco_amts,
                         ktb_rate_by_date=ktb_rates,
                         ktb_amt_by_date=ktb_amts,
                         ytd_borrow=ytd_borrow,
                         ytd_repay=ytd_repay,
                         us_rates=us_rates,
                         market_news=market_news)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"\n✅  {OUTPUT} 생성 완료")
    cwd = os.path.dirname(os.path.abspath(__file__))
    print(f"   자동 실행: 0 0,6 * * 1-5 cd {cwd} && python3 update.py >> cron.log 2>&1")
