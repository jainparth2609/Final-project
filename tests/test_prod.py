import unittest
from collections import deque

import prod


class ProductionLineTests(unittest.TestCase):
    def setUp(self):
        prod.random.seed(7)

    def test_good_skateboard_is_complete_and_passes_final_qc(self):
        parts = {
            name: prod.Component(name, serial=1)
            for name in prod.ProductionLine.COMPONENT_NAMES
        }
        assembly = prod.AssemblyStation(defect_rate=0.0)
        board = assembly.process(parts)
        inspection = prod.FinalInspection()
        inspected = inspection.process(board)
        self.assertIsNotNone(inspected)
        self.assertTrue(inspected.is_complete())
        self.assertIs(inspected.quality, prod.Quality.OK)

    def test_defective_component_is_rejected_with_reason(self):
        maker = prod.ComponentMaker("deck", defect_rate=1.0)
        component = maker.process()
        quality_control = prod.ComponentQualityControl("QC deck")
        result = quality_control.process(component)
        self.assertIsNone(result)
        self.assertNotEqual(component.defect_reason, "")

    def test_incomplete_board_is_rejected(self):
        board = prod.Skateboard(serial=1)
        inspected = prod.FinalInspection().process(board)
        self.assertIsNone(inspected)
        self.assertEqual(board.defect_reason, "Incomplete skateboard assembly")

    def test_line_has_four_required_component_stages(self):
        line = prod.ProductionLine()
        self.assertEqual(
            set(line.COMPONENT_NAMES),
            {"deck", "trucks", "wheels", "bearings"},
        )
        self.assertIsInstance(line.bins["deck"], deque)


if __name__ == "__main__":
    unittest.main()
