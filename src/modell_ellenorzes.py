"""A 2027-es szimuláció modelljének ellenőrzése a 2025–26-os napi és havi adatokon.

1. Regresszió tevékenységenként (napi): óra = fix óra + norma × forgalom. A szimuláció
   tisztán arányos (fix óra = 0); itt megnézzük, igaz-e ez, és mennyire pontos a norma.
2. Rugalmasság: ha a forgalom 10%-kal nő, hány %-kal nő az óra? (arányos modellben 10%)
3. Teljes raktári óra ~ forgalom + hét napja + év (napi).
4. Visszamérés havi szinten: a szimuláció képletével (2026-os normák) számolt órák vs tény,
   2025-re (a modell ezt nem látta) és 2026-ra; összevetve a fix + változó modellel.
5. „Laza idő”: kiszedési tempó ~ terhelés (sor / jelen lévő raktáros).
6. Nem produktív órák: mitől függnek (létszám vagy forgalom)?

A kiugró napokat (|standardizált maradék| > 3) a regresszió után kivesszük és újrabecsülünk.
Hibák: Newey–West (HAC), mert az egymás utáni napok hibái összefüggnek.

Kimenet: output/modell_ellenorzes.xlsx
Futtatás: uv run python src/modell_ellenorzes.py
"""
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

import config as cfg
from feltaro import jelolesek

# A szimuláció bázisnormái (Normák 2027, E oszlop) és 2027-es normái (F oszlop)
SZIM_BAZIS = {"kiszedes": 26.58, "rakodas": 110.57, "beerkezes": 16.05}
SZIM_2027 = {"kiszedes": 30.0, "rakodas": 106.0, "beerkezes": 16.05}

TEVEKENYSEG = {  # tevékenység: (óra oszlop, forgalom oszlop)
    "kiszedes": ("pda_kiszedes_ora", "kiszedett_sor"),
    "rakodas": ("pda_rakodas_ora", "furgon"),
    "beerkezes": ("pda_beerkezes_ora", "beerkezo_sor"),
}
HAC = {"cov_type": "HAC", "cov_kwds": {"maxlags": 5}}


def illeszt(formula: str, d: pd.DataFrame):
    """OLS HAC-hibával; a |standardizált maradék| > 3 napokat kiveszi és újrabecsül."""
    m = smf.ols(formula, d).fit(**HAC)
    std = m.resid / np.sqrt(m.scale)
    tiszta = d.loc[std.abs() <= 3]
    return smf.ols(formula, tiszta).fit(**HAC), len(d) - len(tiszta)


def norma_ertelmezes(nev: str, b: float) -> float:
    # A meredekség óra / egység → a szimuláció mértékegységére
    return 1 / b if nev == "kiszedes" else b * 60


def tevekenyseg_regresszio(r: pd.DataFrame) -> pd.DataFrame:
    sorok = []
    for nev, (ora, x) in TEVEKENYSEG.items():
        m, kivett = illeszt(f"{ora} ~ {x}", r)
        lo, hi = m.conf_int().loc[x]
        mr, _ = illeszt(f"np.log({ora}) ~ np.log({x})", r[(r[ora] > 0) & (r[x] > 0)])
        rlo, rhi = mr.conf_int().iloc[1]
        atlag_ora, atlag_x = m.model.data.frame[ora].mean(), m.model.data.frame[x].mean()
        sorok.append({
            "tevekenyseg": nev, "n_nap": int(m.nobs), "kivett_kiugro": kivett, "R2": m.rsquared,
            "fix_ora_nap": m.params["Intercept"],
            "fix_ora_95_also": m.conf_int().loc["Intercept", 0], "fix_ora_95_felso": m.conf_int().loc["Intercept", 1],
            "fix_ora_aranya_%": 100 * m.params["Intercept"] / atlag_ora,
            "hatarnorma": norma_ertelmezes(nev, m.params[x]),
            "hatarnorma_95_a": norma_ertelmezes(nev, hi if nev == "kiszedes" else lo),
            "hatarnorma_95_b": norma_ertelmezes(nev, lo if nev == "kiszedes" else hi),
            "atlagnorma_minta": norma_ertelmezes(nev, atlag_ora / atlag_x),
            "szimulacio_bazis": SZIM_BAZIS[nev],
            "rugalmassag": mr.params.iloc[1], "rugalmassag_95_also": rlo, "rugalmassag_95_felso": rhi,
        })
    return pd.DataFrame(sorok)


def teljes_ora_regresszio(r: pd.DataFrame):
    r = r.assign(ev2026=(r.index.year == 2026).astype(int), het=r.het_napja.astype(str))
    m, kivett = illeszt("raktar_ora ~ kiszedett_sor + beerkezo_sor + furgon + C(het) + ev2026", r)
    t = pd.DataFrame({"egyutthato": m.params, "also_95": m.conf_int()[0], "felso_95": m.conf_int()[1], "p": m.pvalues})
    # A szimuláció szerinti határóra egységenként, összevetéshez
    t["szimulacio_szerint"] = pd.Series({
        "kiszedett_sor": 1 / SZIM_BAZIS["kiszedes"], "furgon": SZIM_BAZIS["rakodas"] / 60,
        "beerkezo_sor": SZIM_BAZIS["beerkezes"] / 60,
    })
    return t, m.rsquared, int(m.nobs), kivett


def havi(t: pd.DataFrame) -> pd.DataFrame:
    h = t.groupby(t.index.to_period("M")).sum(numeric_only=True)
    h["np_ora"] = h.pda_attarolas_ora + h.pda_egyeb_np_ora + (h.ora_raktaros - h.pda_ora).clip(lower=0)
    h["munkanap"] = t.groupby(t.index.to_period("M"))["regresszioba"].sum()
    return h


def visszameres(h: pd.DataFrame, r: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Havi produktív óra: (A) szimuláció képlete 2026 jan–szept normával, (B) fix + változó modell
    2025-ös napi adatból becsülve (fix óra × munkanap + határnorma × forgalom). Mindkettő 2026-ra
    és 2025-re is; 2025 a normák szempontjából mintán kívüli."""
    bazis = h.loc["2026-01":"2026-09"]
    eredm = pd.DataFrame(index=h.index)
    for nev, (ora, x) in TEVEKENYSEG.items():
        norma_ora_per_egyseg = bazis[ora].sum() / bazis[x].sum()
        eredm[f"{nev}_teny"] = h[ora]
        eredm[f"{nev}_A_szim"] = h[x] * norma_ora_per_egyseg
        m, _ = illeszt(f"{ora} ~ {x}", r.loc["2025"])
        eredm[f"{nev}_B_fixvalt"] = m.params["Intercept"] * h["munkanap"] + m.params[x] * h[x]
    for v in ["teny", "A_szim", "B_fixvalt"]:
        eredm[f"produktiv_{v}"] = eredm[[f"{n}_{v}" for n in TEVEKENYSEG]].sum(axis=1)

    hibak = []
    for idoszak, sel in [("2025 (mintán kívül)", eredm.loc["2025"]), ("2026 jan–szept", eredm.loc["2026"])]:
        for nev in list(TEVEKENYSEG) + ["produktiv"]:
            for v in ["A_szim", "B_fixvalt"]:
                e = sel[f"{nev}_{v}"] / sel[f"{nev}_teny"] - 1
                hibak.append({"idoszak": idoszak, "tetel": nev, "modell": v,
                              "atlagos_abs_hiba_%": 100 * e.abs().mean(), "max_abs_hiba_%": 100 * e.abs().max(),
                              "osszeg_hiba_%": 100 * (sel[f"{nev}_{v}"].sum() / sel[f"{nev}_teny"].sum() - 1)})
    return eredm, pd.DataFrame(hibak)


def laza_ido(r: pd.DataFrame) -> pd.DataFrame:
    d = r[(r.pda_kiszedes_ora > 0) & (r.jelen_raktaros > 0)].assign(
        tempo=lambda x: x.kiszedett_sor / x.pda_kiszedes_ora,
        terheles=lambda x: x.kiszedett_sor / x.jelen_raktaros,
        ev2026=lambda x: (x.index.year == 2026).astype(int))
    m, kivett = illeszt("np.log(tempo) ~ np.log(terheles) + ev2026", d)
    lo, hi = m.conf_int().iloc[1]
    # Tempó a terhelés ötödeiben (kvintilis)
    d["terheles_otod"] = pd.qcut(d.terheles, 5, labels=["1 (legkisebb)", "2", "3", "4", "5 (legnagyobb)"])
    otod = d.groupby("terheles_otod", observed=True).agg(
        napok=("tempo", "size"), terheles_sor_per_fo=("terheles", "mean"), tempo_sor_per_ora=("tempo", "median"),
        np_arany=("pda_egyeb_np_ora", lambda s: (s / d.loc[s.index, "ora_raktaros"]).mean()))
    return pd.DataFrame([{"n_nap": int(m.nobs), "kivett_kiugro": kivett, "R2": m.rsquared,
                          "rugalmassag": m.params.iloc[1], "also_95": lo, "felso_95": hi}]), otod


def nem_produktiv(r: pd.DataFrame) -> pd.DataFrame:
    d = r.assign(np_ora=r.pda_attarolas_ora + r.pda_egyeb_np_ora + (r.ora_raktaros - r.pda_ora).clip(lower=0),
                 ev2026=(r.index.year == 2026).astype(int))
    m, kivett = illeszt("np_ora ~ jelen_raktaros + kiszedett_sor + beerkezo_sor + furgon + ev2026", d)
    t = pd.DataFrame({"egyutthato": m.params, "also_95": m.conf_int()[0], "felso_95": m.conf_int()[1], "p": m.pvalues})
    t.attrs = {"R2": m.rsquared, "n": int(m.nobs), "kivett": kivett}
    return t


def main():
    t = jelolesek(pd.read_parquet(cfg.DATA / "napi.parquet").loc[cfg.ELEMZES_TOL:cfg.ELEMZES_IG])
    r = t[t.regresszioba]
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 30)

    tev = tevekenyseg_regresszio(r)
    teljes, r2, n, kiv = teljes_ora_regresszio(r)
    h = havi(t)
    vm, hibak = visszameres(h, r)
    laza, otod = laza_ido(r)
    np_reg = nem_produktiv(r)

    with pd.ExcelWriter(cfg.OUTPUT / "modell_ellenorzes.xlsx") as xw:
        tev.to_excel(xw, sheet_name="1_tevekenyseg_regr", index=False)
        teljes.to_excel(xw, sheet_name="2_teljes_ora_regr")
        hibak.to_excel(xw, sheet_name="3_visszameres_hiba", index=False)
        vm.to_excel(xw, sheet_name="3_visszameres_havi")
        laza.to_excel(xw, sheet_name="4_laza_ido", index=False)
        otod.to_excel(xw, sheet_name="4_laza_ido_otodok")
        np_reg.to_excel(xw, sheet_name="5_nem_produktiv")
        h.to_excel(xw, sheet_name="havi_adatok")

    print("== 1. Tevékenységenként (napi) ==\n", tev.round(3).T.to_string())
    print(f"\n== 2. Teljes raktári óra (napi), n={n}, kivett={kiv}, R²={r2:.2f} ==\n", teljes.round(4).to_string())
    print("\n== 3. Visszamérés (havi) ==\n", hibak.round(1).to_string(index=False))
    print("\n", vm[["produktiv_teny", "produktiv_A_szim", "produktiv_B_fixvalt"]].round(0).to_string())
    print("\n== 4. Laza idő ==\n", laza.round(3).to_string(index=False), "\n", otod.round(3).to_string())
    print(f"\n== 5. Nem produktív óra (napi), n={np_reg.attrs['n']}, R²={np_reg.attrs['R2']:.2f} ==\n",
          np_reg.round(4).to_string())


if __name__ == "__main__":
    main()
