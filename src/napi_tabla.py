"""Napi adattábla: egy sor = egy nap (2019-01-01 → 2026-09-30).

Források:
- munkaórák: a hivatalos munkaóra-Excel napi jelenléti lapja (Sheet1), a beosztás a hivatalos havi lapról
- PDA-idő: SQL factDurataActivitate + dimActivitatiDepozit
- kiszedett sor: SQL factColectari (a raktáron belüli mozgatás nélkül)
- beérkező sor: SQL daxdbwh WMS-átvétel (XWM_RECEIPT…, 00OD raktár)
- rakodott furgon: SQL dimTransport (OD, belső + kiszervezett járatok)

Kimenet: data/napi.parquet, data/munkaora_napi_szemely.parquet, output/napi_tabla_ellenorzes.xlsx
Futtatás: uv run python src/napi_tabla.py
"""
import calendar
import re

import numpy as np
import pandas as pd

import config as cfg
from db import query

HONAPOK = {
    "ianuarie": 1, "februarie": 2, "martie": 3, "aprilie": 4, "mai": 5, "iunie": 6,
    "iulie": 7, "august": 8, "septembrie": 9, "octombrie": 10, "noiembrie": 11,
    "decembrie": 12, "decemberie": 12,
}


# ---------- Munkaórák (Excel) ----------

def _idoszak_fejlecbol(szoveg: str):
    """A blokkfejléc szövegéből (év, hónap). Két formátum van:
    '... (perioada: 01 noiembrie 2025 - 30 noiembrie 2025)' és 'Perioada: 1/1/2019 - 1/31/2019' vagy '01/04/2019 - 30/04/2019'."""
    s = szoveg.lower()
    m = re.search(r"perioada:\s*\d{1,2}\s+([a-z]+)\s+(\d{4})", s)
    if m and m.group(1) in HONAPOK:
        return int(m.group(2)), HONAPOK[m.group(1)]
    # Számos formátum: a záró dátumból döntjük el, melyik a nap (az mindig ≥ 28)
    m = re.search(r"-\s*(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        a, b, ev = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return ev, (b if a > 12 else a)
    return None


def _marca(sor) -> str | None:
    # 2019-es formátum: A1 sorszám, A2 név, A3 marca; 2021-től: A1 név, A2 marca
    for oszlop in ("A3", "A2"):
        v = str(sor[oszlop]).strip().removesuffix(".0")
        if v.isdigit():
            return v
    return None


def hivatalos_havi() -> pd.DataFrame:
    """A hivatalos havi munkaóra-lap (személy × hónap): beosztás, ledolgozott óra, túlóra."""
    h = pd.read_excel(cfg.MUNKAORA_FAJL, sheet_name="Munkaórák - logisztika", header=2).iloc[:, 1:11]
    h.columns = ["nev", "kod", "ev", "ho", "beosztas", "dolg_ora", "dolg_szn_ora", "tulora", "szerzodes", "ho_ora"]
    h = h.dropna(subset=["kod"])
    h["kod"] = h["kod"].astype(str).str.strip().str.removesuffix(".0")
    h["ev"] = h["ev"].astype(int)
    h["ho"] = h["ho"].astype(int)
    return h


def munkaora_napi(hivatalos: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Napi órák személyenként. A hónapot a blokkfejlécből vesszük (a lap Év/Hónap
    segédoszlopa 2025-ben néhány blokkot rossz hónaphoz rendel). Ha egy személy egy hónapban
    több blokkban is szerepel, azt a sort tartjuk meg, amelynek összege a hivatalos órához legközelebb esik."""
    lap = pd.read_excel(cfg.MUNKAORA_FAJL, sheet_name="Sheet1", header=0, dtype=object)
    sorok = []
    ev = ho = None
    blokk = None
    for idx, sor in lap.iterrows():
        a1 = str(sor["A1"])
        if "erioad" in a1.lower():
            ev, ho = _idoszak_fejlecbol(a1) or (None, None)
            blokk = "BLG-A" if "BLG-A" in a1 else ("kozponti" if "central" in a1 else "egyeb")
            continue
        marca = _marca(sor)
        if marca is None or ev is None:
            continue
        for nap in range(1, calendar.monthrange(ev, ho)[1] + 1):
            v = sor[f"A{nap + 3}"]
            if isinstance(v, (int, float, np.number)) and not pd.isna(v):
                ora, kod = float(v), None
            elif isinstance(v, str) and v.strip() and not re.fullmatch(r"[\d.,\s]*", v):
                ora, kod = 0.0, v.strip().upper()
            elif isinstance(v, str) and v.strip():
                ora, kod = float(v.replace(",", ".")), None
            else:
                ora, kod = 0.0, None  # üres cella vagy dátum típusú érték: nincs munka
            sorok.append((idx, blokk, marca, ev, ho, nap, ora, kod))

    napi = pd.DataFrame(sorok, columns=["lapsor", "blokk", "kod", "ev", "ho", "nap", "ora", "tavollet"])

    # Személy-hónap jelöltek, a hivatalos órához legközelebbi sor marad
    jelolt = napi.groupby(["lapsor", "blokk", "kod", "ev", "ho"], as_index=False)["ora"].sum()
    jelolt = jelolt.merge(hivatalos[["kod", "ev", "ho", "beosztas", "dolg_ora"]], on=["kod", "ev", "ho"], how="left")
    jelolt["elteres"] = (jelolt["ora"] - jelolt["dolg_ora"]).abs()
    valasztott = jelolt.dropna(subset=["dolg_ora"]).sort_values("elteres").drop_duplicates(["kod", "ev", "ho"])

    napi = napi.merge(valasztott[["lapsor", "beosztas"]], on="lapsor", how="inner")
    napi["datum"] = pd.to_datetime(dict(year=napi.ev, month=napi.ho, day=napi.nap))

    # Ellenőrzés személy-hónap szinten: napi összeg vs hivatalos ledolgozott óra
    ell = hivatalos.merge(valasztott[["kod", "ev", "ho", "blokk", "ora"]], on=["kod", "ev", "ho"], how="left")
    ell = ell.rename(columns={"ora": "napi_osszeg"})
    ell["egyezik"] = (ell["napi_osszeg"] - ell["dolg_ora"]).abs() <= 1
    return napi, ell


def munkaora_napi_osszesito(napi: pd.DataFrame) -> pd.DataFrame:
    """Napi összesítés beosztás-csoportonként: óra, jelen lévő fő, távollévők."""
    csop = np.select(
        [napi.beosztas.isin(cfg.RAKTAROS), napi.beosztas.isin(cfg.RAKTARI_VEZETES)],
        ["raktaros", "vezetes"], "egyeb",
    )
    n = napi.assign(csop=csop, jelen=napi.ora > 0,
                    szabadsag=napi.tavollet.eq("CO"), beteg=napi.tavollet.eq("CM"),
                    unnep=napi.tavollet.eq("ZLP"))
    agg = n.groupby(["datum", "csop"]).agg(ora=("ora", "sum"), jelen=("jelen", "sum"),
                                           szabadsag=("szabadsag", "sum"), beteg=("beteg", "sum"))
    agg = agg.unstack("csop", fill_value=0)
    agg.columns = [f"{m}_{c}" for m, c in agg.columns]
    # Munkaszüneti nap: a dolgozók legalább fele ZLP-kódot kapott (egyéni ZLP-kód is előfordul, az nem számít)
    agg["munkaszuneti_nap"] = n.groupby("datum")["unnep"].mean() >= 0.5
    cols = [c for c in agg.columns if c.endswith(("_raktaros", "_vezetes")) or c == "munkaszuneti_nap"]
    return agg[cols]


# ---------- SQL-források ----------

def pda_napi() -> pd.DataFrame:
    """PDA-idő naponta, tevékenységcsoportonként (óra), és a bejelentkezett dolgozók száma."""
    dim = query("select CodActivitate, GrupaActivitate from dbo.dimActivitatiDepozit")
    fakt = query(
        "select DataRef datum, CodActivitate, sum(cast(DurataSec as bigint)) sec "
        "from dbo.factDurataActivitate where DataRef between ? and ? group by DataRef, CodActivitate",
        [cfg.DATUM_TOL, cfg.DATUM_IG],
    )
    f = fakt.merge(dim, on="CodActivitate", how="left")
    f["ora"] = f["sec"].astype(float) / 3600
    f["csoport"] = f["GrupaActivitate"].map(cfg.CSOPORT_GRUPA).fillna("egyeb_np")
    f.loc[f.CodActivitate == cfg.SEGITES_KOD, "csoport"] = "kiszedes"
    f.loc[f.CodActivitate == cfg.EBED_KOD, "csoport"] = "ebed"

    # Bérraktár: fele kiszedés, fele beérkezés
    ber = f[f.CodActivitate == cfg.BERRAKTAR_KOD]
    f = pd.concat([
        f[f.CodActivitate != cfg.BERRAKTAR_KOD],
        ber.assign(csoport="kiszedes", ora=ber.ora / 2),
        ber.assign(csoport="beerkezes", ora=ber.ora / 2),
    ])
    t = f.pivot_table(index="datum", columns="csoport", values="ora", aggfunc="sum", fill_value=0)
    t.columns = [f"pda_{c}_ora" for c in t.columns]
    t["pda_berraktar_ora"] = ber.groupby("datum")["ora"].sum()
    t["pda_dolgozo"] = query(
        "select DataRef datum, count(distinct CodAngajat) n from dbo.factDurataActivitate "
        "where DataRef between ? and ? and CodActivitate <> ? group by DataRef",
        [cfg.DATUM_TOL, cfg.DATUM_IG, cfg.EBED_KOD],
    ).set_index("datum")["n"]
    return t


def kiszedes_napi() -> pd.DataFrame:
    """Kiszedett PDA-sorok naponta. A 'punere la locatie' (raktáron belüli mozgatás, NrDoc = N/A) külön oszlop."""
    return query(
        "select DataColectarii datum, "
        " sum(case when [Tip document] <> 'punere la locatie' and NrDoc <> 'N/A' then 1 else 0 end) kiszedett_sor, "
        " sum(case when [Tip document] = 'punere la locatie' or NrDoc = 'N/A' then 1 else 0 end) belso_mozgatas_sor, "
        " count(distinct EMPLID) kiszedo_dolgozo "
        "from dbo.factColectari where DataColectarii between ? and ? group by DataColectarii",
        [cfg.DATUM_TOL, cfg.DATUM_IG],
    ).set_index("datum")


def beerkezes_napi() -> pd.DataFrame:
    """Beérkező (WMS-ben átvett) sorok naponta, az átvétel tényleges napja szerint, 00OD raktár."""
    return query(
        "select cast(t.CREATEDDATETIME as date) datum, count(distinct t.INVENTTRANSID) beerkezo_sor, "
        " count(distinct j.RECEIPTJOURNALID) atveteli_naplo "
        "from daxdbwh.dbo.XWM_RECEIPTJOURNAL j "
        " join daxdbwh.dbo.XWM_RECEIPTTRANS t on t.RECEIPTJOURNALID = j.RECEIPTJOURNALID and t.DATAAREAID = j.DATAAREAID "
        "where j.INVENTLOCATIONID = '00OD' and j.DATAAREAID = 'mig' "
        " and t.CREATEDDATETIME >= ? and t.CREATEDDATETIME < dateadd(day, 1, cast(? as date)) "
        "group by cast(t.CREATEDDATETIME as date)",
        [cfg.DATUM_TOL, cfg.DATUM_IG],
    ).set_index("datum")


def furgon_napi() -> pd.DataFrame:
    """Rakodott furgonok (OD, belső + kiszervezett járat) és a futárszállítmányok száma a rakodás napja szerint."""
    tipusok = ",".join(f"'{t}'" for t in cfg.FURGON_TIPUSOK)
    return query(
        "select [Data incarcarii] datum, "
        f" sum(case when [Tip transportator] in ({tipusok}) then [Nr furgonete] else 0 end) furgon, "
        f" sum(case when [Tip transportator] in ({tipusok}) then 1 else 0 end) jarat, "
        " sum(case when [Tip transportator] = 'Currier' then 1 else 0 end) futar_szallitmany "
        "from dbo.dimTransport "
        "where [UT transport] = 'OD' and [Depozit transport] = '00OD' and [Data incarcarii] between ? and ? "
        "group by [Data incarcarii]",
        [cfg.DATUM_TOL, cfg.DATUM_IG],
    ).set_index("datum")


# ---------- Összeállítás ----------

def napi_tabla(munkaora: pd.DataFrame) -> pd.DataFrame:
    naptar = pd.DataFrame(index=pd.date_range(cfg.DATUM_TOL, cfg.DATUM_IG, freq="D", name="datum"))
    reszek = [munkaora, pda_napi(), kiszedes_napi(), beerkezes_napi(), furgon_napi()]
    t = naptar
    for r in reszek:
        r.index = pd.to_datetime(r.index)
        # Az SQL decimal típusa object oszlopként jön → float
        t = t.join(r.astype({c: float for c in r.columns if r[c].dtype == object}))
    t["munkaszuneti_nap"] = t["munkaszuneti_nap"].fillna(False).astype(bool)
    szam = t.columns.drop("munkaszuneti_nap")
    t[szam] = t[szam].fillna(0)
    t.insert(0, "het_napja", t.index.dayofweek + 1)  # 1 = hétfő
    t["raktar_ora"] = t["ora_raktaros"] + t["ora_vezetes"]
    pda_munka = [c for c in t.columns if c.startswith("pda_") and c.endswith("_ora")
                 and c not in ("pda_ebed_ora", "pda_berraktar_ora")]
    t["pda_ora"] = t[pda_munka].sum(axis=1)
    return t


def havi_ellenorzes(t: pd.DataFrame, hivatalos: pd.DataFrame) -> pd.DataFrame:
    h = t.groupby([t.index.year.rename("ev"), t.index.month.rename("ho")]).sum(numeric_only=True)
    hiv = hivatalos[hivatalos.beosztas.isin(cfg.RAKTAROS + cfg.RAKTARI_VEZETES)].groupby(["ev", "ho"])["dolg_ora"].sum()
    h["hivatalos_raktar_ora"] = hiv
    h["elteres_ora"] = h["raktar_ora"] - h["hivatalos_raktar_ora"]
    h["pda_lefedettseg"] = h["pda_ora"] / h["ora_raktaros"]
    cols = ["raktar_ora", "hivatalos_raktar_ora", "elteres_ora", "ora_raktaros", "ora_vezetes", "pda_ora",
            "pda_kiszedes_ora", "pda_beerkezes_ora", "pda_rakodas_ora", "pda_attarolas_ora", "pda_egyeb_np_ora",
            "pda_lefedettseg", "kiszedett_sor", "beerkezo_sor", "furgon"]
    return h[cols].reset_index()


def main():
    print("Munkaórák beolvasása (Excel)…")
    hivatalos = hivatalos_havi()
    szemely_napi, szemely_ell = munkaora_napi(hivatalos)
    munkaora = munkaora_napi_osszesito(szemely_napi)

    print("SQL-lekérdezések…")
    t = napi_tabla(munkaora)
    havi = havi_ellenorzes(t, hivatalos)

    cfg.DATA.mkdir(exist_ok=True)
    cfg.OUTPUT.mkdir(exist_ok=True)
    t.to_parquet(cfg.DATA / "napi.parquet")
    szemely_napi.to_parquet(cfg.DATA / "munkaora_napi_szemely.parquet")
    with pd.ExcelWriter(cfg.OUTPUT / "napi_tabla_ellenorzes.xlsx") as xw:
        havi.to_excel(xw, sheet_name="havi", index=False)
        t.reset_index().to_excel(xw, sheet_name="napi", index=False)
        szemely_ell[~szemely_ell.egyezik].to_excel(xw, sheet_name="elteres_szemely_ho", index=False)

    # Rövid összefoglaló
    print(f"\nNapi tábla: {len(t)} nap, {t.shape[1]} oszlop → data/napi.parquet")
    print(f"Személy-hónap egyezés a hivatalos órával: {szemely_ell.egyezik.mean():.1%} "
          f"({(~szemely_ell.egyezik).sum()} eltérő / {len(szemely_ell)})")
    b = t.loc[cfg.BAZIS_TOL:cfg.BAZIS_IG].sum(numeric_only=True)
    print(f"Bázis {cfg.BAZIS_TOL} – {cfg.BAZIS_IG}:")
    print(f"  kiszedés  {b.kiszedett_sor / b.pda_kiszedes_ora:6.1f} sor/óra   ({b.kiszedett_sor:,.0f} sor, {b.pda_kiszedes_ora:,.0f} óra)")
    print(f"  rakodás   {b.pda_rakodas_ora * 60 / b.furgon:6.1f} perc/furgon ({b.furgon:,.0f} furgon, {b.pda_rakodas_ora:,.0f} óra)")
    print(f"  beérkezés {b.pda_beerkezes_ora * 60 / b.beerkezo_sor:6.1f} perc/sor   ({b.beerkezo_sor:,.0f} sor, {b.pda_beerkezes_ora:,.0f} óra)")
    for ev in (2019, 2026):
        s = t.loc[f"{ev}-01-01":f"{ev}-09-30"].sum(numeric_only=True)
        print(f"  raktári effektív óra jan–szept {ev}: {s.raktar_ora:,.0f}")


if __name__ == "__main__":
    main()
