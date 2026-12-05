"""서로 다른 광고 플랫폼 형식의 테스트 CSV 생성 (재현 가능하도록 시드 고정).

실행: python tests/make_fixtures.py
- meta_ads_kr.csv     : Meta 한국어 내보내기 형식, cp949, ￦/천단위 콤마, 합계 행, 음수 광고비 1건, 완전 중복 1건,
                        '신규 고객 확보' 캠페인은 마지막 2주 전환 급감(이상 징후 탐지 검증용)
- google_ads.csv      : Google Ads 보고서 형식, 상단 제목 2줄, Impr./Conv. value, 계산된 CTR/Avg. CPC, Total 행
- minimal_no_date.tsv : 탭 구분, 날짜·매출 없음 (예외 처리 검증용)
- sample_marketing.csv: 표준 영문 컬럼 1,000행, 2024-06 ~ 2025-05 (합성 데이터)
"""
import csv
import datetime as dt
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent / "fixtures"


def meta():
    random.seed(7)
    rows = []
    start = dt.date(2025, 3, 1)
    for d in range(56):
        day = start + dt.timedelta(days=d)
        for c in ["봄 시즌 세일", "리타겟팅_장바구니", "신규 고객 확보"]:
            imp = random.randint(8000, 40000)
            clk = int(imp * random.uniform(.008, .03))
            sp = round(clk * random.uniform(300, 900))
            conv = max(0, int(clk * random.uniform(.03, .06)))
            if c == "신규 고객 확보" and d >= 42:
                conv = int(conv * 0.4)
            rev = conv * random.randint(25000, 60000)
            rows.append([day.strftime("%Y. %m. %d."), c, f"￦{sp:,}", f"{imp:,}", f"{clk:,}", conv, f"￦{rev:,}",
                         f"{clk / imp * 100:.2f}%"])
    rows[5][2] = "￦-12,000"
    rows.append(list(rows[10]))
    with open(OUT / "meta_ads_kr.csv", "w", encoding="cp949", newline="") as f:
        w = csv.writer(f)
        w.writerow(["보고 시작", "캠페인 이름", "지출 금액 (KRW)", "노출", "링크 클릭", "구매", "구매 전환값", "CTR(링크 클릭률)"])
        w.writerows(rows)
        w.writerow(["합계", "", "", "", "", "", "", ""])


def google():
    random.seed(11)
    out = []
    camps = [("Search - Brand", "Search"), ("Search - Generic", "Search"), ("PMax - All", "Performance Max"),
             ("Display - Remarketing", "Display")]
    for d in range(61):
        day = dt.date(2025, 3, 1) + dt.timedelta(days=d)
        for c, t in camps:
            imp = random.randint(1000, 30000)
            clk = int(imp * random.uniform(.01, .08))
            cost = round(clk * random.uniform(.4, 2.5), 2)
            conv = round(clk * random.uniform(.02, .1), 1)
            val = round(conv * random.uniform(40, 120), 2)
            out.append([day.isoformat(), c, t, imp, clk, cost, conv, val, f"{clk / imp * 100:.2f}%",
                        round(cost / clk, 2) if clk else "--"])
    with open(OUT / "google_ads.csv", "w", encoding="utf-8", newline="") as f:
        f.write("Campaign performance report\n\"March 1, 2025 - April 30, 2025\"\n")
        w = csv.writer(f)
        w.writerow(["Day", "Campaign", "Campaign type", "Impr.", "Clicks", "Cost", "Conversions", "Conv. value", "CTR",
                    "Avg. CPC"])
        w.writerows(out)
        w.writerow(["Total: Account", "", "", sum(r[3] for r in out), "", "", "", "", "", ""])


def minimal():
    random.seed(3)
    with open(OUT / "minimal_no_date.tsv", "w", encoding="utf-8") as f:
        f.write("Campaign Name\tAd Cost\tClick\tImpression\tLeads\n")
        for c in "ABCD":
            f.write(f"{c}\t{random.randint(100, 900)}\t{random.randint(50, 400)}\t{random.randint(5000, 20000)}\t"
                    f"{random.randint(1, 30)}\n")


def sample():
    """표준 영문 컬럼 형식. 캠페인마다 효율이 달라 재배분·분류 테스트에 쓴다."""
    random.seed(7)
    camps = {"Always-On Search": 4.2, "Black Friday": 3.1, "Brand Awareness": 1.2, "Newsletter Promo": 5.0,
             "Partner Co-op": 2.0, "Product Launch": 3.6, "Retargeting Q3": 2.6, "Spring Sale": 2.9}
    chans = ["Paid Search", "Paid Social", "Display", "Email", "Video", "Affiliate"]
    start = dt.date(2024, 6, 1)
    rows = []
    for _ in range(1000):
        d = start + dt.timedelta(days=random.randint(0, 364))
        c = random.choice(list(camps))
        impr = random.randint(20000, 120000)
        clicks = int(impr * random.uniform(0.008, 0.035))
        spend = round(clicks * random.uniform(0.6, 2.4), 2)
        conv = max(1, int(clicks * random.uniform(0.02, 0.08)))
        rev = round(spend * camps[c] * random.uniform(0.6, 1.4), 2)
        rows.append([d.isoformat(), c, random.choice(chans), impr, clicks, spend, conv, rev])
    rows.sort(key=lambda r: r[0])
    with open(OUT / "sample_marketing.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "campaign", "channel", "impressions", "clicks", "spend", "conversions", "revenue"])
        w.writerows(rows)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    meta(), google(), minimal(), sample()
    print("ok")
