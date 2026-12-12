"""Catalogue des solutions automatiques ECUTech — usage piste / compétition.

Toutes les modifications sont progressives (rampes sur les axes) pour éviter
les marches dans les cartographies, et passent par les garde-fous de
`base.enforce_safety` (profil « road » par défaut, profil « track » élargi
quand la case « Pousser au maximum » est cochée).

Non fourni : suppression FAP/DPF, EGR, AdBlue/SCR, catalyseur, sondes O2
(dispositifs d'invalidation antipollution).
"""
from __future__ import annotations

import numpy as np

from .base import Context, Param, Solution, SolutionResult, apply_op, axis_grid, ramp, weight, zone_mask


def _max_rpm(ctx: Context) -> float:
    lims = ctx.by_category("rev_limiter")
    if lims:
        return float(max(m.physical(ctx.ecu).max() for m in lims))
    return 6500.0 if ctx.fuel != "diesel" else 4800.0


# ===================================================================== STAGES
class Stage1(Solution):
    id = "stage1"
    name = "Stage 1"
    description = ("Moteur d'origine : limiteurs de couple, volonté conducteur / injection, fumée, "
                   "consigne et limite turbo, pression rail, avance et richesse optionnelles.")
    requires = ["torque_limiter", "boost_target", "driver_wish", "injection", "smoke_limiter"]
    defaults = dict(torque_pct=20, boost_pct=10, boost_max=2500, iq_pct=15, rail_pct=0, ign_deg=0.0,
                    lambda_fl=0.0)
    max_preset = dict(torque_pct=45, boost_pct=25, boost_max=2900, iq_pct=30, rail_pct=8, ign_deg=2.0,
                      lambda_fl=0.80, vmax_off=True, torque_off=True)

    @property
    def params(self):  # type: ignore[override]
        d = self.defaults
        return [
            Param("torque_pct", "Hausse limiteurs de couple", "float", d["torque_pct"], 0, 150, "%"),
            Param("torque_off", "Limiteurs de couple au maximum", "bool", False,
                  help="Relève les limiteurs de couple jusqu'au plafond du profil de sécurité."),
            Param("boost_pct", "Hausse consigne turbo (forte charge)", "float", d["boost_pct"], 0, 90, "%"),
            Param("boost_max", "Pression absolue maximale", "float", d["boost_max"], 1200, 4000, "hPa",
                  help="Plafond turbo absolu."),
            Param("iq_pct", "Hausse injection / fumée (diesel)", "float", d["iq_pct"], 0, 80, "%"),
            Param("rail_pct", "Hausse pression rail (diesel)", "float", d["rail_pct"], 0, 25, "%"),
            Param("ign_deg", "Avance supplémentaire (essence, forte charge)", "float", d["ign_deg"], 0, 8, "°",
                  help="0 = avance d'origine. Carburant 98/102 recommandé."),
            Param("lambda_fl", "Lambda pleine charge cible (0 = inchangé)", "float", d["lambda_fl"], 0, 1.0, "λ",
                  help="Ex. 0.82 pour enrichir à forte charge."),
            Param("vmax_off", "Supprimer le limiteur de vitesse", "bool", False),
        ]

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        e = ctx.ecu
        for m in ctx.by_category("torque_limiter"):
            if p["torque_off"]:
                self.modify(ctx, res, m, "Limiteur de couple au maximum autorisé",
                            lambda v: v * 10 + 1000)
            else:
                self.modify(ctx, res, m, f"Limiteur de couple +{p['torque_pct']:g}%",
                            lambda v: v * (1 + p["torque_pct"] / 100))
        for m in ctx.by_category("driver_wish"):
            pct = p["iq_pct"] if ctx.fuel == "diesel" else p["torque_pct"]
            w = weight(m, e, load=(40, 85))
            self.modify(ctx, res, m, f"Volonté conducteur +{pct:g}% (pédale > 40%)",
                        lambda v, w=w, pct=pct: apply_op(v, "scale_pct", pct, w))
        for m in ctx.by_category("injection", "smoke_limiter"):
            if ctx.fuel != "diesel" and m.category == "injection":
                continue  # essence : l'injection suit la charge (voir solution E85)
            w = weight(m, e, load=(30, 70)) if m.category == "injection" else np.ones((m.rows, m.cols))
            self.modify(ctx, res, m, f"{m.name} +{p['iq_pct']:g}%",
                        lambda v, w=w: apply_op(v, "scale_pct", p["iq_pct"], w))
        if p["rail_pct"] > 0:
            for m in ctx.by_category("rail_pressure"):
                w = weight(m, e, load=(20, 50))
                self.modify(ctx, res, m, f"Pression rail +{p['rail_pct']:g}%",
                            lambda v, w=w: apply_op(v, "scale_pct", p["rail_pct"], w))
        for m in ctx.by_category("boost_target"):
            w = weight(m, e, load=(40, 90), rpm=(1500, 2200))
            self.modify(ctx, res, m, f"Consigne turbo +{p['boost_pct']:g}% (max {p['boost_max']:g} hPa)",
                        lambda v, w=w: np.minimum(apply_op(v, "scale_pct", p["boost_pct"], w),
                                                  np.maximum(v, p["boost_max"])))
        for m in ctx.by_category("boost_limit"):
            self.modify(ctx, res, m, "Limite turbo relevée au-dessus de la consigne",
                        lambda v: np.minimum(v * (1 + (p["boost_pct"] + 5) / 100),
                                             np.maximum(v, p["boost_max"] + 200)))
        if p["ign_deg"] > 0 and ctx.fuel != "diesel":
            for m in ctx.by_category("ignition"):
                w = weight(m, e, load=(70, 110), rpm=(2500, 3500))
                self.modify(ctx, res, m, f"Avance +{p['ign_deg']:g}° forte charge",
                            lambda v, w=w: apply_op(v, "add", p["ign_deg"], w))
            res.warnings.append("Avance augmentée : contrôlez le cliquetis (logs) et utilisez du 98 minimum.")
        if p["lambda_fl"] > 0 and ctx.fuel != "diesel":
            for m in ctx.by_category("lambda_target"):
                w = weight(m, e, load=(90, 140))
                self.modify(ctx, res, m, f"Enrichissement pleine charge λ≤{p['lambda_fl']:g}",
                            lambda v, w=w: apply_op(v, "clamp_max", p["lambda_fl"], w))
        if p.get("vmax_off"):
            for m in ctx.by_category("speed_limiter"):
                self.modify(ctx, res, m, "Limiteur de vitesse au maximum", lambda v: np.full_like(v, 320.0))
        res.notes.append("Vérifiez sur banc / logs : pression turbo réelle, AFR, cliquetis, EGT.")


class Stage2(Stage1):
    id = "stage2"
    name = "Stage 2"
    description = ("Moteur équipé (admission, échangeur, downpipe/échappement). Couple, turbo, "
                   "injection plus élevés, enrichissement pleine charge.")
    defaults = dict(torque_pct=35, boost_pct=20, boost_max=2750, iq_pct=25, rail_pct=5, ign_deg=1.0,
                    lambda_fl=0.82)
    max_preset = dict(torque_pct=70, boost_pct=40, boost_max=3100, iq_pct=45, rail_pct=12, ign_deg=3.0,
                      lambda_fl=0.78, vmax_off=True, torque_off=True)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        super().plan(ctx, p, res)
        res.warnings.append("Stage 2 : nécessite les modifications matérielles adaptées (échangeur, "
                            "échappement, embrayage selon couple).")


class Stage3(Stage1):
    id = "stage3"
    name = "Stage 3 (turbo hybride / gros turbo)"
    description = ("Turbo hybride ou plus gros, injecteurs/pompe renforcés, embrayage renforcé. "
                   "Pression et débit fortement augmentés.")
    defaults = dict(torque_pct=60, boost_pct=40, boost_max=3200, iq_pct=45, rail_pct=10, ign_deg=2.0,
                    lambda_fl=0.80)
    max_preset = dict(torque_pct=120, boost_pct=80, boost_max=3800, iq_pct=75, rail_pct=20, ign_deg=4.0,
                      lambda_fl=0.76, vmax_off=True, torque_off=True)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        super().plan(ctx, p, res)
        res.warnings.append("Stage 3 : à n'utiliser qu'avec le matériel correspondant ; au-delà des "
                            "garde-fous route, activez « Pousser au maximum ». Débits injecteurs à vérifier.")


class TorqueOff(Solution):
    id = "torque_off"
    name = "Suppression limiteurs de couple"
    description = "Relève tous les limiteurs de couple au plafond autorisé par le profil."
    requires = ["torque_limiter"]
    params = [Param("pct", "Hausse", "float", 60, 0, 150, "%")]
    max_preset = dict(pct=150)

    def plan(self, ctx, p, res):
        for m in ctx.by_category("torque_limiter"):
            self.modify(ctx, res, m, f"Limiteur de couple +{p['pct']:g}%", lambda v: v * (1 + p["pct"] / 100))
        res.warnings.append("Vérifiez la tenue de la boîte et de l'embrayage.")


class Overboost(Solution):
    id = "overboost"
    name = "Overboost"
    description = "Surpression dans une fenêtre de régime (milieu de plage), limite turbo relevée."
    requires = ["boost_target", "boost_limit"]
    params = [
        Param("extra_hpa", "Surpression", "float", 200, 0, 800, "hPa"),
        Param("rpm_min", "Régime mini", "int", 2500, 1000, 7000, "tr/min"),
        Param("rpm_max", "Régime maxi", "int", 4500, 1500, 8000, "tr/min"),
        Param("boost_max", "Plafond absolu", "float", 2700, 1200, 4000, "hPa"),
    ]
    max_preset = dict(extra_hpa=500, boost_max=3300)

    def plan(self, ctx, p, res):
        e = ctx.ecu
        lo, hi = p["rpm_min"], max(p["rpm_max"], p["rpm_min"] + 200)
        for m in ctx.by_category("boost_target"):
            w = weight(m, e, load=(50, 90)) * zone_mask(m, e, rpm=(lo, hi))
            self.modify(ctx, res, m, f"Overboost +{p['extra_hpa']:g} hPa {lo}-{hi} tr/min",
                        lambda v, w=w: np.minimum(apply_op(v, "add", p["extra_hpa"], w),
                                                  np.maximum(v, p["boost_max"])))
        for m in ctx.by_category("boost_limit"):
            self.modify(ctx, res, m, "Limite turbo relevée",
                        lambda v: np.minimum(v + p["extra_hpa"] + 150, np.maximum(v, p["boost_max"] + 200)))


class E85(Solution):
    id = "e85"
    name = "E85 / Flex fuel"
    description = ("Bioéthanol : injection augmentée (≈ +30 %), avance relevée à forte charge grâce "
                   "à l'indice d'octane élevé.")
    fuel = "petrol"
    requires = ["injection"]
    params = [
        Param("fuel_pct", "Hausse injection", "float", 30, 0, 45, "%"),
        Param("ign_deg", "Avance supplémentaire forte charge", "float", 2.0, 0, 6, "°"),
    ]
    max_preset = dict(fuel_pct=35, ign_deg=4.0)

    def plan(self, ctx, p, res):
        for m in ctx.by_category("injection"):
            self.modify(ctx, res, m, f"Injection +{p['fuel_pct']:g}%",
                        lambda v: v * (1 + p["fuel_pct"] / 100))
        for m in ctx.by_category("ignition"):
            w = weight(m, ctx.ecu, load=(60, 100), rpm=(2500, 3500))
            self.modify(ctx, res, m, f"Avance +{p['ign_deg']:g}°",
                        lambda v, w=w: apply_op(v, "add", p["ign_deg"], w))
        res.warnings.append("Vérifiez que les injecteurs et la pompe ont la capacité (+30 % de débit), "
                            "et le démarrage à froid.")


class RailPressure(Solution):
    id = "rail"
    name = "Pression rail (diesel)"
    description = "Augmente la consigne de pression rail à moyenne et forte charge."
    fuel = "diesel"
    requires = ["rail_pressure"]
    params = [Param("pct", "Hausse", "float", 8, 0, 25, "%")]
    max_preset = dict(pct=20)

    def plan(self, ctx, p, res):
        for m in ctx.by_category("rail_pressure"):
            w = weight(m, ctx.ecu, load=(15, 40))
            self.modify(ctx, res, m, f"Pression rail +{p['pct']:g}%",
                        lambda v, w=w: apply_op(v, "scale_pct", p["pct"], w))


class PedalSport(Solution):
    id = "pedal_sport"
    name = "Réponse pédale sport"
    description = "Pédale plus réactive sur la plage 10–70 % sans changer la pleine charge."
    requires = ["driver_wish"]
    params = [Param("pct", "Réactivité", "float", 20, 0, 80, "%")]
    max_preset = dict(pct=60)

    def plan(self, ctx, p, res):
        for m in ctx.by_category("driver_wish"):
            g = axis_grid(m, ctx.ecu)
            ped = g.get("pedal", g.get("load"))
            if ped is None:
                continue
            ped = np.asarray(ped, dtype=float)
            w = ramp(ped, 5, 30) * (1 - ramp(ped, 60, 95))
            full = m.physical(ctx.ecu).max()
            self.modify(ctx, res, m, f"Pédale sport +{p['pct']:g}% à mi-course",
                        lambda v, w=w, full=full: np.minimum(apply_op(v, "scale_pct", p["pct"], w),
                                                             np.maximum(v, full)))


class Eco(Solution):
    id = "eco"
    name = "Éco (consommation)"
    description = "Adoucit la volonté conducteur à faible et moyenne pédale ; pleine charge conservée."
    requires = ["driver_wish"]
    params = [Param("pct", "Réduction mi-pédale", "float", 10, 0, 30, "%")]

    def plan(self, ctx, p, res):
        for m in ctx.by_category("driver_wish"):
            w = weight(m, ctx.ecu, load=(5, 25)) * (1 - weight(m, ctx.ecu, load=(55, 85)))
            self.modify(ctx, res, m, f"Pédale adoucie -{p['pct']:g}%",
                        lambda v, w=w: apply_op(v, "scale_pct", -p["pct"], w))


# ================================================================ LIMITEURS
class Hardcut(Solution):
    id = "hardcut"
    name = "Hardcut / Launch control"
    description = ("Limiteur de régime à l'arrêt (launch), coupure franche (bande progressive au "
                   "minimum), flat shift si la carte existe, nouveau régime maxi.")
    requires = ["launch_limiter", "rev_limiter", "rev_limiter_soft", "flat_shift"]
    params = [
        Param("launch_rpm", "Régime de launch", "int", 4000, 1500, 8000, "tr/min"),
        Param("rev_limit", "Régime maxi (0 = inchangé)", "int", 0, 0, 9500, "tr/min"),
        Param("flat_shift_rpm", "Flat shift (0 = inchangé)", "int", 0, 0, 9500, "tr/min"),
        Param("hard", "Coupure franche (réduit la bande progressive)", "bool", True),
    ]
    max_preset = dict(hard=True)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        launches = ctx.by_category("launch_limiter")
        for m in launches:
            self.modify(ctx, res, m, f"Launch à {p['launch_rpm']} tr/min",
                        lambda v: np.full_like(v, float(p["launch_rpm"])))
        if not launches:
            res.warnings.append(
                "Aucune carte « limiteur à l'arrêt » identifiée : le launch control nécessite la carte "
                "dédiée du calculateur (profil ECU / mappack). Seuls le hardcut et le régime maxi sont appliqués.")
        if p["flat_shift_rpm"] > 0:
            fs = ctx.by_category("flat_shift")
            for m in fs:
                self.modify(ctx, res, m, f"Flat shift {p['flat_shift_rpm']} tr/min",
                            lambda v: np.full_like(v, float(p["flat_shift_rpm"])))
            if not fs:
                res.warnings.append("Flat shift : carte dédiée non trouvée (dépend du logiciel ECU).")
        if p["hard"]:
            for m in ctx.by_category("rev_limiter_soft"):
                lo, _ = m.physical_limits()
                self.modify(ctx, res, m, "Bande progressive minimale (coupure franche)",
                            lambda v, lo=lo: np.maximum(np.minimum(v, 20.0), lo))
        if p["rev_limit"] > 0:
            for m in ctx.by_category("rev_limiter"):
                w = weight(m, ctx.ecu, temperature=(50, 70))
                self.modify(ctx, res, m, f"Régime maxi {p['rev_limit']} tr/min (moteur chaud)",
                            lambda v, w=w: apply_op(v, "set", float(p["rev_limit"]), w))
            if p["rev_limit"] > _max_rpm(ctx) + 300:
                res.warnings.append("Régime maxi relevé de plus de 300 tr/min : vérifiez la distribution, "
                                    "les ressorts de soupapes et le turbo.")


class PopsBangs(Solution):
    id = "pops_bangs"
    name = "Pops & Bangs (crépitements)"
    description = ("Crépitements en décélération : retard d'allumage dans la fenêtre de régime "
                   "choisie et maintien de l'injection en décélération.")
    requires = ["ignition_overrun", "overrun_fuel_cut", "ignition"]
    preset = dict(intensity="moyen", rpm_min=2000, rpm_max=5000)
    max_preset = dict(intensity="extrême", rpm_min=1500, rpm_max=7500, cold=True)
    retard = {"doux": -6.0, "moyen": -12.0, "agressif": -20.0, "extrême": -30.0}

    @property
    def params(self):  # type: ignore[override]
        d = self.preset
        return [
            Param("intensity", "Intensité", "choice", d["intensity"], choices=list(self.retard)),
            Param("rpm_min", "Régime mini", "int", d["rpm_min"], 1000, 8000, "tr/min"),
            Param("rpm_max", "Régime maxi", "int", d["rpm_max"], 1500, 9500, "tr/min"),
            Param("cold", "Actif aussi moteur froid", "bool", False),
        ]

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        e = ctx.ecu
        target = self.retard[p["intensity"]]
        lo, hi = p["rpm_min"], max(p["rpm_max"], p["rpm_min"] + 100)
        ovr = ctx.by_category("ignition_overrun")
        for m in ovr:
            mask = zone_mask(m, e, rpm=(lo, hi)).astype(float)
            self.modify(ctx, res, m, f"Allumage décélération {target:g}° entre {lo}-{hi} tr/min",
                        lambda v, mask=mask: apply_op(v, "clamp_max", target, mask))
        if not ovr:
            for m in ctx.by_category("ignition"):
                mask = zone_mask(m, e, rpm=(lo, hi), load=(0, 12)).astype(float)
                if mask.sum() == 0:
                    continue
                self.modify(ctx, res, m, f"Retard zone pied levé (charge < 12%) {target:g}°",
                            lambda v, mask=mask: apply_op(v, "clamp_max", target, mask))
                res.warnings.append(f"{m.name} : pas de carte d'allumage dédiée à la décélération, "
                                    "la zone très faible charge de l'allumage principal est utilisée.")
        for m in ctx.by_category("overrun_fuel_cut"):
            w = np.ones((m.rows, m.cols)) if p["cold"] else weight(m, e, temperature=(55, 75))
            self.modify(ctx, res, m, f"Injection maintenue en décélération jusqu'à {hi} tr/min"
                        + ("" if p["cold"] else " (moteur chaud)"),
                        lambda v, w=w: apply_op(v, "clamp_min", float(hi), w))
        res.warnings.append("Augmente fortement la température échappement : use catalyseur, turbo, "
                            "silencieux.")


class Flames(PopsBangs):
    id = "flames"
    name = "Flammes (pops & bangs agressif)"
    description = "Préréglage agressif des pops & bangs sur une fenêtre de régime étendue."
    preset = dict(intensity="agressif", rpm_min=2500, rpm_max=6500)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        super().plan(ctx, p, res)
        res.warnings.append("Flammes : échappement compétition requis.")


class AntiLag(PopsBangs):
    id = "antilag"
    name = "Anti-lag (rallye)"
    description = ("Maintien du turbo en charge pied levé : retard d'allumage extrême et injection "
                   "maintenue en décélération sur toute la plage utile.")
    preset = dict(intensity="extrême", rpm_min=2500, rpm_max=7500)
    max_preset = dict(intensity="extrême", rpm_min=2000, rpm_max=8500, cold=True)

    def plan(self, ctx, p, res):
        super().plan(ctx, p, res)
        if not ctx.by_category("throttle"):
            res.warnings.append("Anti-lag complet : nécessite aussi l'ouverture papillon pied levé "
                                "(carte papillon non identifiée) — seule la partie allumage/injection est faite.")
        res.warnings.append("Anti-lag : durée de vie turbo et collecteur très réduite (usage rallye).")


class DeepIdle(Solution):
    id = "deep_idle"
    name = "Deep idle (ralenti grave)"
    description = "Ralenti abaissé et allumage retardé au ralenti pour une sonorité plus grave."
    requires = ["idle_target"]
    params = [
        Param("drop_rpm", "Baisse du ralenti", "int", 100, 0, 500, "tr/min"),
        Param("min_rpm", "Ralenti minimum", "int", 650, 500, 900, "tr/min"),
        Param("ign_retard", "Retard allumage au ralenti", "float", 3.0, 0, 15, "°"),
    ]
    max_preset = dict(drop_rpm=300, min_rpm=550, ign_retard=10)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        e = ctx.ecu
        for m in ctx.by_category("idle_target"):
            w = weight(m, e, temperature=(50, 70))
            self.modify(ctx, res, m, f"Ralenti -{p['drop_rpm']} tr/min (min {p['min_rpm']}) moteur chaud",
                        lambda v, w=w: np.maximum(apply_op(v, "add", -float(p["drop_rpm"]), w),
                                                  np.minimum(v, float(p["min_rpm"]))))
        if p["ign_retard"] > 0 and ctx.fuel != "diesel":
            for m in ctx.by_category("ignition"):
                mask = zone_mask(m, e, rpm=(0, 1100), load=(0, 30)).astype(float)
                if mask.sum() == 0:
                    continue
                self.modify(ctx, res, m, f"Retard {p['ign_retard']:g}° zone ralenti",
                            lambda v, mask=mask: apply_op(v, "add", -p["ign_retard"], mask))
        res.warnings.append("Un ralenti trop bas peut provoquer vibrations et calages : validez sur véhicule.")


class IdleUp(Solution):
    id = "idle_up"
    name = "Ralenti piste (anti-calage)"
    description = "Ralenti relevé moteur chaud (arbre à cames piste, embrayage compétition)."
    requires = ["idle_target"]
    params = [Param("rpm", "Ralenti chaud", "int", 1000, 700, 2000, "tr/min")]

    def plan(self, ctx, p, res):
        for m in ctx.by_category("idle_target"):
            w = weight(m, ctx.ecu, temperature=(50, 70))
            self.modify(ctx, res, m, f"Ralenti {p['rpm']} tr/min moteur chaud",
                        lambda v, w=w: apply_op(v, "clamp_min", float(p["rpm"]), w))


class VmaxOff(Solution):
    id = "vmax_off"
    name = "Limiteur de vitesse (Vmax)"
    description = "Modifie la vitesse maximale autorisée par le calculateur."
    requires = ["speed_limiter"]
    params = [Param("vmax", "Vitesse maxi", "int", 300, 100, 400, "km/h")]
    max_preset = dict(vmax=400)

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        for m in ctx.by_category("speed_limiter"):
            self.modify(ctx, res, m, f"Vmax {p['vmax']} km/h", lambda v: np.full_like(v, float(p["vmax"])))
        res.warnings.append("Respectez l'indice de vitesse des pneumatiques.")


class RevLimit(Solution):
    id = "rev_limit"
    name = "Régime maxi"
    description = "Ajuste le limiteur de régime (moteur chaud)."
    requires = ["rev_limiter"]
    params = [Param("rpm", "Nouveau régime maxi", "int", 6800, 3000, 9500, "tr/min")]

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        for m in ctx.by_category("rev_limiter"):
            w = weight(m, ctx.ecu, temperature=(50, 70))
            self.modify(ctx, res, m, f"Limiteur {p['rpm']} tr/min",
                        lambda v, w=w: apply_op(v, "set", float(p["rpm"]), w))


SOLUTIONS: dict[str, Solution] = {s.id: s for s in
                                  (Stage1(), Stage2(), Stage3(), TorqueOff(), Overboost(), E85(),
                                   RailPressure(), PedalSport(), Eco(), Hardcut(), PopsBangs(), Flames(),
                                   AntiLag(), DeepIdle(), IdleUp(), VmaxOff(), RevLimit())}

REFUSED = {
    "dpf_off": "Suppression FAP/DPF", "egr_off": "Suppression EGR", "adblue_off": "Suppression AdBlue/SCR",
    "cat_off": "Suppression catalyseur", "o2_off": "Suppression sondes lambda aval",
}
