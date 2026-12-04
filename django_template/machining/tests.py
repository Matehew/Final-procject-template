import math

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from . import engine
from .models import Machine, Material, Tool


class FormulaTests(TestCase):
    def test_spindle_speed(self):
        # vc = 100 m/min, D = 10 mm -> n = 3183 obr/min
        self.assertAlmostEqual(engine.spindle_speed(100, 10), 3183.1, places=1)

    def test_full_slot_engagement_is_180_degrees(self):
        self.assertAlmostEqual(engine.engagement_angle_deg(10, 10), 180)

    def test_mean_chip_thickness_full_slot(self):
        # pełny rowek: hm = 2/π * fz
        self.assertAlmostEqual(engine.mean_chip_thickness(0.1, 10, 10), 2 / math.pi * 0.1, places=5)

    def test_chip_thinning(self):
        self.assertEqual(engine.chip_thinning_factor(5, 10), 1.0)
        self.assertAlmostEqual(engine.chip_thinning_factor(1, 10), 10 / (2 * math.sqrt(9)), places=5)
        self.assertEqual(engine.chip_thinning_factor(0.01, 10), engine.MAX_CHIP_THINNING_FACTOR)


class RecommendationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_demo_data", stdout=open("/dev/null", "w"))
        cls.c45 = Material.objects.get(name="C45")
        cls.machine = Machine.objects.get(name="Centrum pionowe 8000")

    def test_slot_8x8_tools_fit(self):
        job = engine.Job("slot", self.c45, self.machine, width=8, length=20, depth=8)
        results, _ = engine.recommend(job)
        self.assertTrue(results)
        for r in results:
            self.assertLessEqual(r.tool.diameter, 8)
            self.assertGreaterEqual(r.tool.usable_depth, 8)
            self.assertAlmostEqual(r.ap * r.passes, 8, places=1)
            self.assertLessEqual(r.n, self.machine.max_rpm)
            self.assertAlmostEqual(r.vf, r.fz * r.tool.flutes * r.n, delta=2)

    def test_drill_matches_diameter_and_depth(self):
        job = engine.Job("drill", self.c45, self.machine, hole_diameter=6.8, depth=30)
        results, _ = engine.recommend(job)
        self.assertTrue(results)
        for r in results:
            self.assertEqual(r.tool.diameter, 6.8)
            self.assertGreaterEqual(r.tool.max_depth_ratio * 6.8, 30)

    def test_machine_rpm_limit(self):
        alu = Material.objects.get(name="EN AW-6082 T6")
        job = engine.Job("slot", alu, self.machine, width=6, length=30, depth=6)
        results, _ = engine.recommend(job)
        self.assertTrue(all(r.n <= 8000 for r in results))

    def test_power_limit(self):
        weak = Machine.objects.get(name="Frezarka konwencjonalna")
        job = engine.Job("contour", self.c45, weak, depth=30, radial_stock=5, contour_length=300)
        results, _ = engine.recommend(job)
        for r in results:
            self.assertLessEqual(r.power_kw, weak.max_power_kw * weak.efficiency + 0.01)

    def test_too_short_tool_rejected(self):
        job = engine.Job("slot", self.c45, None, width=4, length=10, depth=50)
        results, rejected = engine.recommend(job)
        self.assertEqual(results, [])
        self.assertTrue(any("za krótki" in r for r in rejected))


class ImportTests(TestCase):
    def test_import_sample_csv(self):
        from pathlib import Path
        path = Path(__file__).parent / "sample_data" / "tools_template.csv"
        call_command("import_tools", str(path), stdout=open("/dev/null", "w"))
        tool = Tool.objects.get(catalog_number="ABC-0800")
        self.assertEqual(tool.cutting_data.count(), 2)
        self.assertAlmostEqual(tool.cutting_data.get(operation="slot").fz, 0.035)


class ViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_demo_data", stdout=open("/dev/null", "w"))

    def test_index_and_lists(self):
        for name in ("machining:index", "machining:tools", "machining:materials"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_slot_query(self):
        m = Material.objects.get(name="C45")
        resp = self.client.get(reverse("machining:index"), {
            "operation": "slot", "material": m.pk, "width": 8, "length": 20, "depth": 8,
        })
        self.assertContains(resp, "Najlepszy wybór")

    def test_missing_fields(self):
        m = Material.objects.get(name="C45")
        resp = self.client.get(reverse("machining:index"), {"operation": "drill", "material": m.pk})
        self.assertContains(resp, "Wymagane dla wybranej operacji")
