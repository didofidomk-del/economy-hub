"""Tier-1 curated indicator registry with comparable_group definitions."""
from __future__ import annotations

import json
from pathlib import Path

from economy_hub.db import SeriesMeta

ECOS_BASE_URL = "https://ecos.bok.or.kr/api/StatisticSearch"
FRED_BASE_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
UST_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value="
TWSE_INDEX_URL = "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST"

# Core FRED daily & macro series
FRED_SPECS: list[dict] = [
    dict(code="DEXKOUS", country="KOR", category="fx", label_ko="원·달러 환율 (FRED 뉴욕 정오)", label_en="KRW/USD Exchange Rate (FRED NY Noon)", freq="D", unit="KRW/USD", seasonal_adj="NSA", comparable_group="fx_krw_usd_d", is_core=True, signed=False),
    dict(code="DGS2", country="USA", category="rates", label_ko="미국 국채 2년물 금리", label_en="US 2-Year Treasury Yield", freq="D", unit="%", seasonal_adj="NSA", comparable_group="bond_2y_d", is_core=True, signed=True),
    dict(code="DGS10", country="USA", category="rates", label_ko="미국 국채 10년물 금리", label_en="US 10-Year Treasury Yield", freq="D", unit="%", seasonal_adj="NSA", comparable_group="bond_10y_d", is_core=True, signed=True),
    dict(code="DTWEXBGS", country="USA", category="fx", label_ko="미국 명목 광의 달러지수", label_en="Nominal Broad U.S. Dollar Index", freq="D", unit="Jan 2006=100", seasonal_adj="NSA", comparable_group="usd_broad_d", is_core=True, signed=False),
    dict(code="CPIAUCNS", country="USA", category="inflation", label_ko="미국 소비자물가지수", label_en="US CPI All Urban Consumers", freq="M", unit="1982-84=100", seasonal_adj="NSA", comparable_group="cpi_index_m", is_core=True, signed=False),
    dict(code="UNRATE", country="USA", category="labor", label_ko="미국 실업률", label_en="US Unemployment Rate", freq="M", unit="%", seasonal_adj="SA", comparable_group="unemployment_sa_m", is_core=True, signed=False),
    dict(code="GDPC1", country="USA", category="growth", label_ko="미국 실질 GDP", label_en="US Real GDP (Chained 2017 USD, SAAR)", freq="Q", unit="Billions of Chained 2017 Dollars", seasonal_adj="SA", comparable_group="gdp_real_q", is_core=True, signed=False),
    dict(code="PAYEMS", country="USA", category="labor", label_ko="미국 비농업 고용", label_en="US Nonfarm Payrolls", freq="M", unit="Thousands of Persons", seasonal_adj="SA", comparable_group="nonfarm_payrolls_m", is_core=True, signed=False),
]

# Core ECOS series collected every daily run
ECOS_CORE_SPECS: list[dict] = [
    dict(path="731Y001/0000001", freq="D", expected_unit="원", unit="KRW/USD", category="fx", label_ko="원·달러 환율 (한국은행 매매기준율)", label_en="KRW/USD Base Rate (BOK)", seasonal_adj="NSA", comparable_group="fx_krw_usd_d", is_core=True, window_days=365),
    dict(path="722Y001/0101000", freq="D", expected_unit="연%", unit="%", category="rates", label_ko="한국은행 기준금리", label_en="Bank of Korea Base Rate", seasonal_adj="NSA", comparable_group="policy_rate_d", is_core=True, window_days=365),
    dict(path="901Y009/0", freq="M", expected_unit="2020=100", unit="2020=100", category="inflation", label_ko="한국 소비자물가지수", label_en="Korea CPI", seasonal_adj="NSA", comparable_group="cpi_index_m", is_core=True, window_periods=120),
    dict(path="901Y027/I61BC/I28B", freq="M", expected_unit="%", unit="%", category="labor", label_ko="한국 실업률", label_en="Korea Unemployment Rate", seasonal_adj="SA", comparable_group="unemployment_sa_m", is_core=True, window_periods=120),
    dict(path="200Y104/1400", freq="Q", expected_unit="십억원", unit="십억원", category="growth", label_ko="한국 실질 GDP", label_en="Korea Real GDP", seasonal_adj="SA", comparable_group="gdp_real_q", is_core=True, window_periods=120),
    # Key external & domestic market indicators needed for daily briefing
    dict(path="731Y001/0000002", freq="D", expected_unit="원", unit="KRW/100JPY", category="fx", label_ko="원·엔(100엔) 환율 (매매기준율)", label_en="KRW/100JPY Base Rate (BOK)", seasonal_adj="NSA", comparable_group="fx_krw_jpy_d", is_core=False, window_days=365),
    dict(path="731Y001/0000003", freq="D", expected_unit="원", unit="KRW/EUR", category="fx", label_ko="원·유로 환율 (매매기준율)", label_en="KRW/EUR Base Rate (BOK)", seasonal_adj="NSA", comparable_group="fx_krw_eur_d", is_core=False, window_days=365),
    dict(path="817Y002/010200000", freq="D", expected_unit="연%", unit="%", category="rates", label_ko="한국 국고채 3년물 금리", label_en="Korea 3-Year Treasury Yield", seasonal_adj="NSA", comparable_group="bond_3y_d", is_core=False, window_days=365),
    dict(path="802Y001/0001000", freq="D", expected_unit="1980.01.04=100", unit="1980.01.04=100", category="markets", label_ko="코스피지수", label_en="KOSPI Index", seasonal_adj="NSA", comparable_group="equity_index_d", is_core=False, window_days=365),
    dict(path="301Y013/000000", freq="M", expected_unit="백만달러", unit="백만달러", category="external", label_ko="한국 경상수지", label_en="Korea Current Account Balance", seasonal_adj="NSA", comparable_group="current_account_m", is_core=False, window_periods=120),
    dict(path="403Y001/*AA", freq="M", expected_unit="2020=100", unit="2020=100", category="external", label_ko="한국 수출금액지수", label_en="Korea Export Value Index", seasonal_adj="NSA", comparable_group="export_value_idx_m", is_core=False, window_periods=120),
    dict(path="403Y003/*AA", freq="M", expected_unit="2020=100", unit="2020=100", category="external", label_ko="한국 수입금액지수", label_en="Korea Import Value Index", seasonal_adj="NSA", comparable_group="import_value_idx_m", is_core=False, window_periods=120),
    dict(path="402Y014/*AA/W", freq="M", expected_unit="2020=100", unit="2020=100", category="external", label_ko="한국 수출물가지수", label_en="Korea Export Price Index", seasonal_adj="NSA", comparable_group="export_price_idx_m", is_core=False, window_periods=120),
    dict(path="401Y015/*AA/W", freq="M", expected_unit="2020=100", unit="2020=100", category="external", label_ko="한국 수입물가지수", label_en="Korea Import Price Index", seasonal_adj="NSA", comparable_group="import_price_idx_m", is_core=False, window_periods=120),
    dict(path="161Y006/BBHA00", freq="M", expected_unit="십억원", unit="십억원", category="money", label_ko="한국 M2 (광의통화, 평잔)", label_en="Korea M2 Broad Money", seasonal_adj="NSA", comparable_group="m2_m", is_core=False, window_periods=120),
    dict(path="151Y001/1000000", freq="Q", expected_unit="십억원", unit="십억원", category="credit", label_ko="한국 가계신용", label_en="Korea Household Credit", seasonal_adj="NSA", comparable_group="household_credit_q", is_core=False, window_periods=120),
]

ECB_CURRENCIES = "USD GBP CHF JPY CNY KRW INR IDR AUD CAD MXN BRL SGD HKD PLN SEK".split()

UST_TENORS = [
    ("1MONTH", "1개월"),
    ("2MONTH", "2개월"),
    ("3MONTH", "3개월"),
    ("4MONTH", "4개월"),
    ("6MONTH", "6개월"),
    ("1YEAR", "1년"),
    ("2YEAR", "2년"),
    ("3YEAR", "3년"),
    ("5YEAR", "5년"),
    ("7YEAR", "7년"),
    ("10YEAR", "10년"),
    ("20YEAR", "20년"),
    ("30YEAR", "30년"),
]

WDI_COUNTRIES: dict[str, tuple[str, str]] = {
    "KOR": ("한국", "South Korea"),
    "USA": ("미국", "United States"),
    "CHN": ("중국", "China"),
    "JPN": ("일본", "Japan"),
    "DEU": ("독일", "Germany"),
    "IND": ("인도", "India"),
    "VNM": ("베트남", "Vietnam"),
    "IDN": ("인도네시아", "Indonesia"),
    "CAN": ("캐나다", "Canada"),
    "AUS": ("호주", "Australia"),
}

WDI_INDICATORS: dict[str, tuple[str, str, str, str, str]] = {
    "NY.GDP.MKTP.CD": ("명목 GDP", "Nominal GDP", "USD", "growth", "wdi_gdp_usd_a"),
    "NY.GDP.MKTP.KD.ZG": ("실질 GDP 성장률", "Real GDP Growth", "%", "growth", "wdi_gdp_growth_a"),
    "NY.GDP.PCAP.CD": ("1인당 GDP", "GDP per Capita", "USD", "growth", "wdi_gdp_pc_a"),
    "NE.EXP.GNFS.ZS": ("GDP 대비 재화·서비스 수출", "Exports (% of GDP)", "%", "external", "wdi_exp_gdp_a"),
    "NE.IMP.GNFS.ZS": ("GDP 대비 재화·서비스 수입", "Imports (% of GDP)", "%", "external", "wdi_imp_gdp_a"),
    "BN.CAB.XOKA.GD.ZS": ("GDP 대비 경상수지", "Current Account (% of GDP)", "%", "external", "wdi_cab_gdp_a"),
    "SP.POP.TOTL": ("인구", "Population", "명", "demographics", "wdi_pop_a"),
    "FP.CPI.TOTL.ZG": ("연간 소비자물가 상승률", "CPI Inflation (Annual)", "%", "inflation", "wdi_cpi_a"),
    "SL.UEM.TOTL.ZS": ("실업률 (ILO 추정)", "Unemployment Rate (ILO)", "%", "labor", "wdi_unemp_a"),
}

ASIA_PRICE_SPECS: dict[str, tuple[str, str, str, str, str]] = {
    "CN_CPI": ("NBS", "CHN", "중국 소비자물가 (전년동월비)", "China CPI YoY", "cpi_yoy_m"),
    "CN_PPI": ("NBS", "CHN", "중국 공업제품 생산자물가 (전년동월비)", "China PPI YoY", "ppi_yoy_m"),
    "TW_CPI": ("DGBAS", "TWN", "대만 소비자물가 (전년동월비)", "Taiwan CPI YoY", "cpi_yoy_m"),
    "TW_PPI": ("DGBAS", "TWN", "대만 생산자물가 (전년동월비)", "Taiwan PPI YoY", "ppi_yoy_m"),
}

# Curated international comparison series (IMF, OECD, BIS, BOJ)
INTL_SDMX_TABLES: dict[str, dict] = {
    "WEO": dict(
        org="IMF",
        base_url="https://api.imf.org/external/sdmx/2.1/data/IMF.RES,WEO,9.0.0/",
        flow="IMF.RES,WEO,9.0.0",
        dims=("COUNTRY", "INDICATOR", "FREQUENCY"),
        key="KOR+USA+JPN.NGDP_RPCH+PCPIPCH+LUR+BCA_NGDPD+GGXWDG_NGDP.A",
        freq="A",
        unit="%",
    ),
    "CPI": dict(
        org="IMF",
        base_url="https://api.imf.org/external/sdmx/2.1/data/IMF.STA,CPI,5.0.0/",
        flow="IMF.STA,CPI,5.0.0",
        dims=("COUNTRY", "INDEX_TYPE", "COICOP_1999", "TYPE_OF_TRANSFORMATION", "FREQUENCY"),
        key="KOR+USA+JPN.CPI._T.YOY_PCH_PA_PT.M",
        freq="M",
        unit="% YoY",
    ),
    "CLI": dict(
        org="OECD",
        base_url="https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_CLI,4.1/",
        flow="OECD.SDD.STES,DSD_STES@DF_CLI,4.1",
        dims=("REF_AREA", "FREQ", "MEASURE", "UNIT_MEASURE", "ACTIVITY", "ADJUSTMENT", "TRANSFORMATION", "TIME_HORIZ", "METHODOLOGY"),
        key="KOR+USA+JPN.M.LI+BCICP+CCICP.IX._Z.AA.IX._Z.H",
        freq="M",
        unit="index",
    ),
    "DSR": dict(
        org="BIS",
        base_url="https://stats.bis.org/api/v1/data/BIS,WS_DSR,1.0/",
        flow="BIS,WS_DSR,1.0",
        dims=("FREQ", "BORROWERS_CTY", "DSR_BORROWERS"),
        key="Q.KR+US+JP.N+P+H",
        freq="Q",
        unit="%",
    ),
    "EER": dict(
        org="BIS",
        base_url="https://stats.bis.org/api/v1/data/BIS,WS_EER,1.0/",
        flow="BIS,WS_EER,1.0",
        dims=("FREQ", "EER_TYPE", "EER_BASKET", "REF_AREA"),
        key="M.N+R.B.KR+US+JP",
        freq="M",
        unit="index",
    ),
    "TC": dict(
        org="BIS",
        base_url="https://stats.bis.org/api/v1/data/BIS,WS_TC,2.0/",
        flow="BIS,WS_TC,2.0",
        dims=("FREQ", "BORROWERS_CTY", "TC_BORROWERS", "TC_LENDERS", "VALUATION", "UNIT_TYPE", "TC_ADJUST"),
        key="Q.KR+US+JP.G+N+H+P+C.A.M.770.A",
        freq="Q",
        unit="% GDP",
    ),
    "POLICY": dict(
        org="BIS",
        base_url="https://stats.bis.org/api/v1/data/BIS,WS_CBPOL,1.0/",
        flow="BIS,WS_CBPOL,1.0",
        dims=("FREQ", "REF_AREA"),
        key="M.KR+US+JP+XM+CN+GB",
        freq="M",
        unit="%",
    ),
}

BOJ_CORE_SERIES: dict[str, list[dict]] = {
    "FM01": [
        dict(code="STRDCLUCON", freq="D", expected_unit="percent per annum", unit="%", category="rates", label_ko="일본 무담보 익일물 콜금리 평균", label_en="Japan Uncollateralized Overnight Call Rate Avg", comparable_group="call_rate_d"),
    ],
    "FM08": [
        dict(code="FXERD01", freq="D", expected_unit="Yen per U.S. Dollar", unit="JPY/USD", category="fx", label_ko="엔·달러 환율 (도쿄 09시)", label_en="JPY/USD Tokyo 09:00", comparable_group="fx_jpy_usd_d"),
        dict(code="FXERD04", freq="D", expected_unit="Yen per U.S. Dollar", unit="JPY/USD", category="fx", label_ko="엔·달러 환율 (도쿄 17시)", label_en="JPY/USD Tokyo 17:00", comparable_group="fx_jpy_usd_d"),
        dict(code="FXERM07", freq="M", expected_unit="Yen per U.S. Dollar", unit="JPY/USD", category="fx", label_ko="엔·달러 환율 (17시 월평균)", label_en="JPY/USD 17:00 Monthly Avg", comparable_group="fx_jpy_usd_m"),
    ],
    "MD02": [
        dict(code="MAM1YAM2M2MO", freq="M", expected_unit="%", unit="% YoY", category="money", label_ko="일본 M2 평잔 전년동월비", label_en="Japan M2 YoY", comparable_group="m2_yoy_m"),
        dict(code="MAM1YAM3M3MO", freq="M", expected_unit="%", unit="% YoY", category="money", label_ko="일본 M3 평잔 전년동월비", label_en="Japan M3 YoY", comparable_group="m3_yoy_m"),
    ],
}


def load_ecos_catalog() -> dict[str, list]:
    path = Path(__file__).with_name("ecos_catalog.json")
    return json.loads(path.read_text(encoding="utf-8"))


def fred_series_meta() -> list[SeriesMeta]:
    return [
        SeriesMeta(
            series_id=f"FRED:{s['code']}",
            org="FRED",
            code=s["code"],
            country=s["country"],
            category=s["category"],
            label_ko=s["label_ko"],
            label_en=s["label_en"],
            freq=s["freq"],
            unit=s["unit"],
            seasonal_adj=s["seasonal_adj"],
            comparable_group=s["comparable_group"],
            source_url=FRED_BASE_URL + s["code"],
            is_core=s["is_core"],
        )
        for s in FRED_SPECS
    ]


def ecos_core_series_meta() -> list[SeriesMeta]:
    return [
        SeriesMeta(
            series_id=f"ECOS:{s['path']}",
            org="ECOS",
            code=s["path"],
            country="KOR",
            category=s["category"],
            label_ko=s["label_ko"],
            label_en=s["label_en"],
            freq=s["freq"],
            unit=s["unit"],
            seasonal_adj=s["seasonal_adj"],
            comparable_group=s["comparable_group"],
            source_url=ECOS_BASE_URL,
            is_core=s["is_core"],
        )
        for s in ECOS_CORE_SPECS
    ]
