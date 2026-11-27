"""PDA-napló mintázatai (2025-01 → 2026-09), blokk szinten.

- Kerek blokkok: a nem produktív blokkok közül hány pontosan 15/30/60 perc többszöröse
  (utólag, becslésből beírt idő gyanúja) – összevetve a produktív blokkokkal.
- Hosszú blokkok: a nem produktív idő mekkora része 60 percnél hosszabb blokkban van.
- Napszak és műszak vége: a nem produktív idő aránya óránként, és a dolgozó napjának utolsó órájában.
- Nem rögzített idő: a jelenléti ív napi órája − a PDA-n rögzített idő (ebéddel), dolgozó-naponként.

Kimenet: output/pda_mintazat.xlsx
Futtatás: uv run python src/pda_mintazat.py
"""
import numpy as np
import pandas as pd

import config as cfg
from db import query


def blokkok() -> pd.DataFrame:
    b = query(
        "select f.CodAngajat dolgozo, f.DataRef datum, f.CodActivitate kod, d.Activitate tevekenyseg, "
        " d.GrupaActivitate grupa, d.Tipactivitate tipus, f.timeID kezdo_perc, f.EndDate vege, f.DurataSec sec "
        "from dbo.factDurataActivitate f join dbo.dimActivitatiDepozit d on d.CodActivitate = f.CodActivitate "
        "where f.DataRef between ? and ?", [cfg.ELEMZES_TOL, cfg.ELEMZES_IG])
    b["datum"] = pd.to_datetime(b.datum)
    b["vege"] = pd.to_datetime(b.vege)
    b["perc"] = b.sec / 60
    b["kezdet"] = b.vege - pd.to_timedelta(b.sec, unit="s")
    # Besorolás: produktív / nem produktív (az áttárolás a döntés szerint nem produktív) / ebéd
    b["osztaly"] = np.where(b.kod == cfg.EBED_KOD, "ebed",
                            np.where((b.tipus == "Nem produktiv") | (b.grupa == "Attarolas"), "nem_produktiv", "produktiv"))
    b.loc[b.kod == cfg.SEGITES_KOD, "osztaly"] = "produktiv"  # segítés: a kiszedéshez tartozik
    return b


def kerek_es_hosszu(b: pd.DataFrame) -> pd.DataFrame:
    b = b[b.perc >= 5]
    kerek = lambda p, m: (np.abs(p - m * np.round(p / m)) <= 0.5)  # ±30 mp-en belül a többszörös
    t = b.groupby("osztaly").apply(lambda g: pd.Series({
        "blokk": len(g), "ora": g.perc.sum() / 60,
        "kerek_15p_%": 100 * kerek(g.perc, 15).mean(), "kerek_30p_%": 100 * kerek(g.perc, 30).mean(),
        "60p_felett_ido_%": 100 * g.perc.where(g.perc > 60, 0).sum() / g.perc.sum(),
        "120p_felett_ido_%": 100 * g.perc.where(g.perc > 120, 0).sum() / g.perc.sum(),
        "median_perc": g.perc.median(),
    }), include_groups=False)
    # Véletlen időtartamnál a 15 perces többszörös esélye kb. 1/15 = 6,7%
    np_t = b[b.osztaly == "nem_produktiv"].groupby("tevekenyseg").apply(lambda g: pd.Series({
        "ora": g.perc.sum() / 60, "median_perc": g.perc.median(),
        "kerek_15p_%": 100 * kerek(g.perc, 15).mean(),
        "60p_felett_ido_%": 100 * g.perc.where(g.perc > 60, 0).sum() / g.perc.sum(),
    }), include_groups=False).sort_values("ora", ascending=False)
    return t, np_t


def napszak(b: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    b = b[b.osztaly != "ebed"].copy()
    b["ora_napszak"] = b.kezdet.dt.hour
    n = b.pivot_table(index="ora_napszak", columns="osztaly", values="perc", aggfunc="sum", fill_value=0) / 60
    n["np_arany_%"] = 100 * n.nem_produktiv / (n.nem_produktiv + n.produktiv)
    # Műszak vége: a dolgozó napjának utolsó 60 perce vs a nap többi része
    utolso = b.groupby(["dolgozo", "datum"])["vege"].transform("max")
    b["resz"] = np.where(b.kezdet >= utolso - pd.Timedelta(minutes=60), "utolso_60_perc", "nap_tobbi_resze")
    v = b.pivot_table(index="resz", columns="osztaly", values="perc", aggfunc="sum") / 60
    v["np_arany_%"] = 100 * v.nem_produktiv / (v.nem_produktiv + v.produktiv)
    return n, v


def nem_rogzitett(b: pd.DataFrame) -> pd.DataFrame:
    jelen = pd.read_parquet(cfg.DATA / "munkaora_napi_szemely.parquet")
    jelen = jelen[(jelen.beosztas.isin(cfg.RAKTAROS)) & (jelen.ora > 0)
                  & jelen.datum.between(cfg.ELEMZES_TOL, cfg.ELEMZES_IG)][["kod", "datum", "ora"]]
    pda = (b.groupby(["dolgozo", "datum"])["perc"].sum() / 60).rename("pda_ora").reset_index()
    d = jelen.merge(pda, left_on=["kod", "datum"], right_on=["dolgozo", "datum"], how="left").fillna({"pda_ora": 0})
    # A jelenléti ív az ebédet nem tartalmazza; a PDA-idő ebéddel együtt van itt → az ebédet levonjuk
    ebed = (b[b.osztaly == "ebed"].groupby(["dolgozo", "datum"])["perc"].sum() / 60).rename("ebed_ora").reset_index()
    d = d.merge(ebed, on=["dolgozo", "datum"], how="left").fillna({"ebed_ora": 0})
    d["rogzitetlen_ora"] = (d.ora - (d.pda_ora - d.ebed_ora)).clip(lower=0)
    d["kategoria"] = pd.cut(d.pda_ora - d.ebed_ora, [-0.01, 0.01, 4, 7, 99],
                            labels=["nincs PDA", "< 4 óra", "4–7 óra", "≥ 7 óra"])
    k = d.groupby("kategoria", observed=True).agg(dolgozo_nap=("ora", "size"), jelenleti_ora=("ora", "sum"),
                                                  rogzitetlen_ora=("rogzitetlen_ora", "sum"))
    k["rogzitetlen_reszesedes_%"] = 100 * k.rogzitetlen_ora / k.rogzitetlen_ora.sum()
    # Kik a tartósan nem rögzítők?
    dolg = d.groupby("kod").agg(napok=("ora", "size"), jelen_ora=("ora", "sum"), rogzitetlen=("rogzitetlen_ora", "sum"))
    dolg["rogzitetlen_%"] = 100 * dolg.rogzitetlen / dolg.jelen_ora
    return k, dolg.sort_values("rogzitetlen", ascending=False)


def main():
    pd.set_option("display.width", 250)
    b = blokkok()
    kh, np_t = kerek_es_hosszu(b)
    n, v = napszak(b)
    k, dolg = nem_rogzitett(b)
    with pd.ExcelWriter(cfg.OUTPUT / "pda_mintazat.xlsx") as xw:
        kh.to_excel(xw, sheet_name="kerek_hosszu")
        np_t.to_excel(xw, sheet_name="nem_prod_tevekenysegek")
        n.to_excel(xw, sheet_name="napszak")
        v.to_excel(xw, sheet_name="muszak_vege")
        k.to_excel(xw, sheet_name="nem_rogzitett")
        dolg.to_excel(xw, sheet_name="nem_rogzitett_dolgozok")
    print(f"Blokkok: {len(b):,}")
    print(kh.round(1).to_string(), "\n\n", np_t.round(1).head(14).to_string())
    print("\n", n.round(1).to_string(), "\n\n", v.round(1).to_string())
    print("\n", k.round(1).to_string(), "\n\n", dolg.head(8).round(1).to_string())


if __name__ == "__main__":
    main()
