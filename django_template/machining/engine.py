"""Silnik doboru narzędzi i parametrów skrawania.

Wzory (standardowe, jak w poradnikach producentów narzędzi):

    n   = vc * 1000 / (π * D)                 [obr/min]
    vf  = fz * z * n                          [mm/min]   (frezowanie)
    vf  = fn * n                              [mm/min]   (wiercenie)
    hm  – średnia grubość wióra (frezowanie, κr = 90°):
          hm = 360 * ae * fz / (π * D * φ),  φ = arccos(1 - 2 ae / D) [°]
    kc  = kc1.1 * hm^(-mc)                    [N/mm²]
    Pc  = ap * ae * vf * kc / (60 * 10^6)     [kW]       (frezowanie)
    Pc  = fn * vc * D * kc / 240 000          [kW]       (wiercenie)
    Mc  = Pc * 30 000 / (π * n)               [Nm]

Przy małym ae (< D/2) posuw na ostrze jest zwiększany tak, aby zachować
grubość wióra przewidzianą przez producenta (kompensacja "chip thinning").
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .models import CuttingData, Machine, Material, Operation, Tool, ToolType

# Ile razy maksymalnie można zwiększyć fz przy kompensacji pocieniania wióra.
MAX_CHIP_THINNING_FACTOR = 2.0
# Przy obróbce rowka / kieszeni z rampą preferujemy frez mniejszy od szerokości.
MIN_SLOT_TOOL_RATIO = 0.5
# Grubość warstwy pozostawiona na wykończenie konturu kieszeni [mm].
FINISH_ALLOWANCE = 0.2


# --------------------------------------------------------------------------- #
# Opis zadania
# --------------------------------------------------------------------------- #


@dataclass
class Job:
    operation: str
    material: Material
    machine: Machine | None = None
    # rowek / kieszeń (fasolka): szerokość, długość, głębokość
    width: float | None = None
    length: float | None = None
    depth: float | None = None
    # gabaryt: wysokość ścianki = depth, naddatek promieniowy, długość konturu
    radial_stock: float | None = None
    contour_length: float | None = None
    # planowanie: szerokość × długość powierzchni, naddatek = depth
    # wiercenie: średnica otworu, głębokość = depth
    hole_diameter: float | None = None
    hole_count: int = 1


@dataclass
class Recommendation:
    tool: Tool
    data: CuttingData
    vc: float
    n: int
    fz: float
    vf: int
    ap: float
    ae: float
    passes: int
    hm: float
    kc: float
    power_kw: float
    torque_nm: float
    mrr_cm3: float
    time_min: float
    strategy: str
    warnings: list[str] = field(default_factory=list)
    score: float = 0.0

    @property
    def time_label(self):
        if self.time_min < 1:
            return f"{self.time_min * 60:.0f} s"
        return f"{self.time_min:.1f} min"

    @property
    def feed_label(self):
        return "fn [mm/obr]" if self.tool.tool_type == ToolType.DRILL else "fz [mm/ostrze]"


# --------------------------------------------------------------------------- #
# Wzory
# --------------------------------------------------------------------------- #


def spindle_speed(vc: float, d: float) -> float:
    return vc * 1000 / (math.pi * d)


def cutting_speed(n: float, d: float) -> float:
    return n * math.pi * d / 1000


def engagement_angle_deg(ae: float, d: float) -> float:
    ratio = min(max(ae / d, 0.0), 1.0)
    return math.degrees(math.acos(1 - 2 * ratio))


def mean_chip_thickness(fz: float, ae: float, d: float) -> float:
    phi = engagement_angle_deg(ae, d)
    if phi == 0:
        return 0.0
    return 360 * ae * fz / (math.pi * d * phi)


def chip_thinning_factor(ae: float, d: float) -> float:
    """Ile razy można zwiększyć fz, aby hmax przy ae < D/2 było jak przy ae = D/2."""
    if ae >= d / 2:
        return 1.0
    factor = d / (2 * math.sqrt(ae * (d - ae)))
    return min(factor, MAX_CHIP_THINNING_FACTOR)


def specific_cutting_force(material: Material, h: float) -> float:
    h = max(h, 0.005)
    return material.kc11 * h ** (-material.mc)


# --------------------------------------------------------------------------- #
# Dobór
# --------------------------------------------------------------------------- #


TOOL_TYPES_FOR = {
    Operation.SLOT: [ToolType.END_MILL],
    Operation.CONTOUR: [ToolType.END_MILL],
    Operation.FACE: [ToolType.FACE_MILL, ToolType.END_MILL],
    Operation.DRILL: [ToolType.DRILL],
}


def candidate_data(job: Job):
    qs = CuttingData.objects.select_related("tool", "tool__manufacturer").filter(
        iso_group=job.material.iso_group,
        operation=job.operation,
        tool__tool_type__in=TOOL_TYPES_FOR[job.operation],
    )
    if job.operation == Operation.DRILL:
        d = job.hole_diameter
        qs = qs.filter(tool__diameter__gte=d - 0.01, tool__diameter__lte=d + 0.01)
    elif job.operation == Operation.SLOT:
        qs = qs.filter(tool__diameter__lte=job.width + 1e-6)
    return qs


def recommend(job: Job, limit: int = 10) -> tuple[list[Recommendation], list[str]]:
    """Zwraca listę rekomendacji (najlepsza pierwsza) i listę odrzuconych narzędzi z powodem."""
    planner = {
        Operation.SLOT: _plan_slot,
        Operation.CONTOUR: _plan_contour,
        Operation.FACE: _plan_face,
        Operation.DRILL: _plan_drill,
    }[job.operation]

    results, rejected = [], []
    for data in candidate_data(job):
        reason_or_rec = planner(job, data)
        if isinstance(reason_or_rec, str):
            rejected.append(f"{data.tool}: {reason_or_rec}")
        else:
            results.append(reason_or_rec)

    results.sort(key=lambda r: r.score)
    return results[:limit], rejected


def _base_speeds(job: Job, tool: Tool, data: CuttingData, warnings: list[str]):
    vc = data.vc_nominal * job.material.vc_factor
    n = spindle_speed(vc, tool.diameter)
    if job.machine and n > job.machine.max_rpm:
        n = job.machine.max_rpm
        vc = cutting_speed(n, tool.diameter)
        warnings.append(
            f"Obroty ograniczone przez maszynę do {n} obr/min (vc spada do {vc:.0f} m/min)."
        )
    return vc, n


def _finalize(job, tool, data, *, vc, n, fz, vf, ap, ae, passes, hm, kc, power,
              path_mm, strategy, warnings, extra_penalty=0.0):
    machine = job.machine
    if machine and vf > machine.max_feed:
        scale = machine.max_feed / vf
        vf = machine.max_feed
        power *= scale
        warnings.append(f"Posuw ograniczony przez maszynę do {vf:.0f} mm/min.")
    if machine:
        available = machine.max_power_kw * machine.efficiency
        if power > available:
            # zmniejszamy posuw, aby zmieścić się w mocy wrzeciona
            scale = available / power
            vf *= scale
            power = available
            warnings.append(
                f"Moc skrawania przekracza dostępną ({available:.1f} kW) – posuw zmniejszony."
            )
    torque = power * 30000 / (math.pi * n) if n else 0
    time_min = path_mm / vf if vf else math.inf
    mrr = ap * ae * vf / 1000 if tool.tool_type != ToolType.DRILL else (
        math.pi * tool.diameter ** 2 / 4 * vf / 1000
    )

    # Ocena: czas obróbki + kary za ryzyka (smukłość, wiele przejść, ostrzeżenia)
    score = time_min
    slenderness = (job.depth or 0) / tool.diameter
    if slenderness > 3:
        score *= 1 + 0.15 * (slenderness - 3)
    score *= 1 + 0.05 * len(warnings) + extra_penalty

    return Recommendation(
        tool=tool, data=data, vc=round(vc, 1), n=round(n), fz=round(fz, 4),
        vf=round(vf), ap=round(ap, 2), ae=round(ae, 2), passes=passes,
        hm=round(hm, 4), kc=round(kc), power_kw=round(power, 2),
        torque_nm=round(torque, 2), mrr_cm3=round(mrr, 2),
        time_min=round(time_min, 2), strategy=strategy, warnings=warnings,
        score=score,
    )


def _check_reach(tool: Tool, depth: float) -> str | None:
    if depth > tool.usable_depth:
        return (
            f"za krótki – może wejść na {tool.usable_depth:g} mm, "
            f"wymagane {depth:g} mm"
        )
    return None


def _plan_slot(job: Job, data: CuttingData):
    """Rowek / fasolka (kieszeń podłużna z zaokrąglonymi końcami).

    * D == szerokość  → frezowanie rowka pełną szerokością (ae = D).
    * D < szerokość   → wejście po rampie/helisie, frezowanie kieszeni
                        i przejście wykańczające po konturze.
    """
    tool, width, length, depth = data.tool, job.width, job.length, job.depth
    d = tool.diameter
    length = max(length or width, width)
    warnings: list[str] = []

    if d > width + 1e-6:
        return f"średnica {d:g} mm większa od szerokości rowka {width:g} mm"
    if d < width * MIN_SLOT_TOOL_RATIO:
        return f"średnica {d:g} mm zbyt mała w stosunku do szerokości (nieefektywne)"
    if not tool.center_cutting:
        return "nie skrawa przez środek – nie można zagłębić się w materiał"
    if reason := _check_reach(tool, depth):
        return reason

    full_slot = abs(d - width) < 1e-6
    ap_max = min(data.ap_max * d, tool.cutting_length)
    passes = max(1, math.ceil(depth / ap_max - 1e-9))
    ap = depth / passes
    vc, n = _base_speeds(job, tool, data, warnings)

    if full_slot:
        ae = d
        fz = data.fz
        straight = length - width
        path = passes * (straight + d)  # + wejście rampą na każdym poziomie
        strategy = (
            f"Rowek pełną szerokością frezem Ø{d:g}: {passes} przejść po ap={ap:.2f} mm, "
            f"wejście rampą (kąt ≤ 3°) lub wiercenie otworu startowego. "
            f"Wymiar szerokości zależy od bicia freza – dla tolerancji ≤ IT9 wybierz "
            f"mniejszy frez i przejście wykańczające."
        )
        extra_penalty = 0.10  # dokładność wymiaru gorsza niż przy wykańczaniu
    else:
        # Zgrubnie: na każdym poziomie helisa w osi jednego końca, przejazd osią
        # rowka (pełne zaangażowanie ae = D), potem pętle po konturze
        # (odsunięte o naddatek) zbierające resztę szerokości.
        straight = length - width
        ae = d
        fz = data.fz
        side_stock = (width - d) / 2 - FINISH_ALLOWANCE
        loops = math.ceil(side_stock / (0.5 * d) - 1e-9) if side_stock > 0 else 0
        loop_len = 2 * straight + math.pi * (width - d)
        rough_path = passes * (math.pi * (width - d) + straight + loops * loop_len)
        finish_path = loop_len
        path = rough_path + finish_path
        helix = min(width - d, d)
        strategy = (
            f"Kieszeń frezem Ø{d:g}: na każdym z {passes} poziomów (ap={ap:.2f} mm) "
            f"wejście po helisie Ø{helix + d:.1f} mm, przejazd osią rowka"
            + (f" i {loops} pętl(e) po konturze" if loops else "")
            + f", naddatek {FINISH_ALLOWANCE} mm na ścianach; na końcu przejście "
            f"wykańczające po konturze na pełną głębokość (wymiar szerokości z korekcji promienia)."
        )
        extra_penalty = 0.0

    if data.ae_max < 1 and ae > data.ae_max * d:
        warnings.append(
            f"Producent dopuszcza ae ≤ {data.ae_max:g}×D – przy rowku zmniejsz ap/fz."
        )

    hm = mean_chip_thickness(fz, ae, d)
    kc = specific_cutting_force(job.material, hm)
    vf = fz * tool.flutes * n
    power = ap * ae * vf * kc / 60e6

    if tool.flutes >= 4 and full_slot and job.material.iso_group in "NPM":
        warnings.append(
            f"{tool.flutes} ostrza przy pełnym rowku – utrudniona ewakuacja wióra, "
            f"rozważ 2–3 ostrza lub mniejsze ap."
        )
    if depth / d > 3:
        warnings.append(f"Głęboki rowek ({depth / d:.1f}×D) – ryzyko ugięcia i drgań.")

    hole_count = max(job.hole_count, 1)
    return _finalize(
        job, tool, data, vc=vc, n=n, fz=fz, vf=vf, ap=ap, ae=ae, passes=passes,
        hm=hm, kc=kc, power=power,
        path_mm=path * hole_count, strategy=strategy, warnings=warnings,
        extra_penalty=extra_penalty,
    )


def _plan_contour(job: Job, data: CuttingData):
    """Frezowanie gabarytu (obwiedni) bokiem freza."""
    tool, depth = data.tool, job.depth
    d = tool.diameter
    warnings: list[str] = []
    stock = job.radial_stock
    if reason := _check_reach(tool, depth):
        return reason

    ae_limit = data.ae_max * d
    radial_passes = max(1, math.ceil(stock / ae_limit - 1e-9))
    ae = stock / radial_passes

    ap_limit = min(data.ap_max * d, tool.cutting_length)
    axial_passes = max(1, math.ceil(depth / ap_limit - 1e-9))
    ap = depth / axial_passes

    vc, n = _base_speeds(job, tool, data, warnings)
    fz = data.fz * chip_thinning_factor(ae, d)
    hm = mean_chip_thickness(fz, ae, d)
    kc = specific_cutting_force(job.material, hm)
    vf = fz * tool.flutes * n
    power = ap * ae * vf * kc / 60e6

    passes = radial_passes * axial_passes
    path = passes * job.contour_length
    if axial_passes == 1 and ap > 1.5 * d:
        warnings.append("Duże ap przy małej średnicy – kontroluj ugięcie freza (ściana może wyjść stożkowa).")

    strategy = (
        f"Frezowanie współbieżne bokiem freza Ø{d:g}: {axial_passes}× ap={ap:.2f} mm, "
        f"{radial_passes}× ae={ae:.2f} mm. Ostatnie przejście wykańczające "
        f"ae≈0,1–0,3 mm na pełnej wysokości ścianki poprawi jakość powierzchni."
    )
    return _finalize(
        job, tool, data, vc=vc, n=n, fz=fz, vf=vf, ap=ap, ae=ae, passes=passes,
        hm=hm, kc=kc, power=power, path_mm=path,
        strategy=strategy, warnings=warnings,
    )


def _plan_face(job: Job, data: CuttingData):
    """Planowanie powierzchni width × length, naddatek = depth."""
    tool, stock = data.tool, job.depth
    d = tool.diameter
    warnings: list[str] = []

    ae = min(0.75 * d, data.ae_max * d, job.width)  # ~75% D – zalecane przy planowaniu
    ap_limit = min(data.ap_max * d, tool.cutting_length)
    axial_passes = max(1, math.ceil(stock / ap_limit - 1e-9))
    ap = stock / axial_passes

    vc, n = _base_speeds(job, tool, data, warnings)
    fz = data.fz * chip_thinning_factor(ae, d)
    hm = mean_chip_thickness(fz, ae, d)
    kc = specific_cutting_force(job.material, hm)
    vf = fz * tool.flutes * n
    power = ap * ae * vf * kc / 60e6

    stripes = max(1, math.ceil(job.width / ae - 1e-9))
    path = axial_passes * stripes * (job.length + d)
    if tool.tool_type == ToolType.END_MILL:
        warnings.append("Frez walcowo-czołowy zamiast głowicy – planowanie będzie wolniejsze.")
    strategy = (
        f"Planowanie narzędziem Ø{d:g}: {stripes} pasów po ae={ae:.1f} mm, "
        f"{axial_passes}× ap={ap:.2f} mm. Ustaw narzędzie mimośrodowo względem krawędzi "
        f"(wejście z cienkim wiórem)."
    )
    return _finalize(
        job, tool, data, vc=vc, n=n, fz=fz, vf=vf, ap=ap, ae=ae, passes=axial_passes,
        hm=hm, kc=kc, power=power, path_mm=path,
        strategy=strategy, warnings=warnings,
    )


def _plan_drill(job: Job, data: CuttingData):
    tool, depth = data.tool, job.depth
    d = tool.diameter
    warnings: list[str] = []
    if abs(d - job.hole_diameter) > 0.01:
        return f"średnica {d:g} mm ≠ {job.hole_diameter:g} mm"
    if reason := _check_reach(tool, depth):
        return reason

    vc, n = _base_speeds(job, tool, data, warnings)
    fn = data.fz
    kr = math.radians((tool.point_angle or 140) / 2)
    hm = fn / 2 * math.sin(kr)
    kc = specific_cutting_force(job.material, hm)
    vf = fn * n
    power = fn * vc * d * kc / 240000

    ratio = depth / d
    if ratio > 5 and not tool.internal_coolant:
        warnings.append("Głębokość > 5×D bez chłodzenia wewnętrznego – stosuj cykl z wycofaniem (G83).")
        strategy = "Wiercenie z łamaniem/wycofaniem wióra (G83), krok ≈ 1×D."
        cycle_factor = 1.6
    elif ratio > 3 and not tool.internal_coolant:
        strategy = "Wiercenie z łamaniem wióra (G73), krok ≈ 2×D."
        cycle_factor = 1.2
    else:
        strategy = "Wiercenie ciągłe (G81)" + (", chłodzenie przez narzędzie." if tool.internal_coolant else ".")
        cycle_factor = 1.0
    tip = d / 2 / math.tan(kr)
    path = (depth + tip + 1) * cycle_factor * max(job.hole_count, 1)

    return _finalize(
        job, tool, data, vc=vc, n=n, fz=fn, vf=vf, ap=d / 2, ae=d, passes=1,
        hm=hm, kc=kc, power=power, path_mm=path,
        strategy=strategy, warnings=warnings,
    )
