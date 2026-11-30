# -----------------------------------------------------------------------------
# ANNEX.cs — unit tests for the map invariants and the map-recipe bounds.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""The generated board is only fair if these properties hold on every draw:

- the land components partition the mask exactly, biggest first;
- territories partition the mainland exactly and respect the minimum size;
- adjacency is symmetric, and an island reaches the war only by ferry;
- a map recipe from the dashboard stays inside sane bounds.
"""
import unittest

import server


class MaskTest(unittest.TestCase):
    def test_rectangle_fills_every_cell(self):
        mask = server.make_mask("rectangle", 5, 4)
        self.assertEqual(len(mask), 20)
        self.assertTrue(all(mask))

    def test_diamond_keeps_the_centre_and_drops_the_corners(self):
        mask = server.make_mask("diamond", 9, 9)
        self.assertTrue(mask[4 * 9 + 4])
        self.assertFalse(mask[0])
        self.assertEqual(mask, list(reversed(mask)))  # symmetric about the centre

    def test_unknown_shape_is_refused(self):
        with self.assertRaises(ValueError):
            server.make_mask("triangle", 5, 4)


class ComponentsTest(unittest.TestCase):
    def test_components_partition_the_land_biggest_first(self):
        cells = [cell for comp in server.COMPONENTS for cell in comp]
        self.assertEqual(len(cells), len(set(cells)))  # no cell in two components
        self.assertEqual(set(cells),
                         {i for i, land in enumerate(server.MASK) if land})
        sizes = [len(comp) for comp in server.COMPONENTS]
        self.assertEqual(sizes, sorted(sizes, reverse=True))

    def test_each_component_is_connected(self):
        for comp in server.COMPONENTS:
            allowed = set(comp)
            seen = {comp[0]}
            stack = [comp[0]]
            while stack:
                for neighbour in server.neighbors(stack.pop()):
                    if neighbour in allowed and neighbour not in seen:
                        seen.add(neighbour)
                        stack.append(neighbour)
            self.assertEqual(seen, allowed, "a component must be one connected mass")


def land_cells():
    """Every playable cell: the mainland plus its islands."""
    return {cell for comp in server.COMPONENTS for cell in comp}


class RegionsTest(unittest.TestCase):
    def test_regions_partition_the_land_exactly(self):
        regions = server.make_regions()
        cells = [cell for cells_ in regions.values() for cell in cells_]
        self.assertEqual(len(cells), len(set(cells)))
        self.assertEqual(set(cells), land_cells())
        for root, cells_ in regions.items():
            self.assertEqual(root, min(cells_))
            self.assertGreaterEqual(len(cells_), server.MIN_REGION_CELLS)

    def test_the_same_salt_draws_the_same_partition(self):
        self.assertEqual(server.make_regions(3), server.make_regions(3))

    def test_each_island_stays_one_region(self):
        regions = server.make_regions()
        for comp in server.COMPONENTS[1:]:
            with self.subTest(island=comp[0]):
                owners = [cells_ for cells_ in regions.values()
                          if set(cells_) & set(comp)]
                self.assertEqual(len(owners), 1)
                self.assertTrue(set(comp) <= set(owners[0]))


class AdjacencyTest(unittest.TestCase):
    def test_adjacency_is_symmetric_and_free_of_self_loops(self):
        root, adjacent, links = server.derive_adjacency(server.make_regions())
        self.assertEqual(set(root), land_cells())
        for region, others in adjacent.items():
            self.assertNotIn(region, others)
            for other in others:
                self.assertIn(region, adjacent[other])
        for pair in links:
            first, second = tuple(pair)
            self.assertIn(second, adjacent[first])
            self.assertIn(first, adjacent[second])

    def test_islands_reach_the_mainland_only_by_ferry(self):
        regions = server.make_regions()
        root, adjacent, links = server.derive_adjacency(regions)
        for comp in server.COMPONENTS[1:]:
            island = next(region for region, cells_ in regions.items()
                          if comp[0] in cells_)
            with self.subTest(island=island):
                self.assertFalse(set(regions[island]) & server.MAINLAND)
                ferry = {pair for pair in links if island in pair}
                self.assertTrue(ferry, "every island needs a ferry route")
                for pair in ferry:
                    other = next(iter(pair - {island}))
                    self.assertTrue(set(regions[other]) & server.MAINLAND)
                for cell in regions[island]:
                    self.assertFalse(set(server.neighbors(cell)) & server.MAINLAND,
                                     "an island must not touch the mainland")


class SyntheticIslandTest(unittest.TestCase):
    """One island, one moat, known geometry — no dependence on the generator."""

    WIDTH, HEIGHT = 12, 9

    def setUp(self):
        self.saved = {name: getattr(server, name) for name in
                      ("GRID_W", "GRID_H", "COMPONENTS", "MAINLAND", "SHAPE_SEED")}
        mainland = {y * self.WIDTH + x
                    for x in range(1, 7) for y in range(1, 7)}
        island = {y * self.WIDTH + x
                  for x in range(9, 11) for y in range(3, 5)}
        mask = [i in mainland | island for i in range(self.WIDTH * self.HEIGHT)]
        server.GRID_W, server.GRID_H = self.WIDTH, self.HEIGHT
        server.COMPONENTS = server.mask_components(mask)
        server.MAINLAND = set(server.COMPONENTS[0])
        server.SHAPE_SEED = "synthetic"

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(server, name, value)

    def test_the_island_gets_one_region_and_two_ferry_routes(self):
        regions = server.make_regions()
        self.assertEqual({cell for cells_ in regions.values() for cell in cells_},
                         land_cells())
        island_cells = set(server.COMPONENTS[1])
        owners = [region for region, cells_ in regions.items()
                  if island_cells <= set(cells_)]
        self.assertEqual(len(owners), 1)
        island = owners[0]

        root, adjacent, links = server.derive_adjacency(regions)
        self.assertFalse(set(regions[island]) & server.MAINLAND)
        ferry = {pair for pair in links if island in pair}
        self.assertEqual(len(ferry), 2)  # a 4-cell island anchors to its two nearest coasts
        for pair in ferry:
            other = next(iter(pair - {island}))
            self.assertTrue(set(regions[other]) & server.MAINLAND)
        self.assertEqual({next(iter(pair - {island})) for pair in ferry},
                         set(adjacent[island]))


class MapSettingsTest(unittest.TestCase):
    def setUp(self):
        self.saved = {name: getattr(server, name) for name in
                      ("SHAPE", "GRID_W", "GRID_H", "ISLAND_COUNT",
                       "BLOB_FILL", "OBJECTIVE_COUNT")}
        server.SHAPE, server.GRID_W, server.GRID_H = "blob", 20, 15
        server.ISLAND_COUNT, server.BLOB_FILL, server.OBJECTIVE_COUNT = 2, 0.55, 4

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(server, name, value)

    def test_missing_fields_keep_the_recipe_in_play(self):
        self.assertEqual(server.clean_map_settings({}),
                         {"shape": "blob", "width": 20, "height": 15, "islands": 2,
                          "fill": 0.55, "objectives": 4, "seed": None})

    def test_values_are_clamped_to_their_bounds(self):
        self.assertEqual(server.clean_map_settings({"width": 8})["width"], 8)
        self.assertEqual(server.clean_map_settings({"width": 40})["width"], 40)
        self.assertEqual(server.clean_map_settings({"height": 8})["height"], 8)
        self.assertEqual(server.clean_map_settings({"islands": 0})["islands"], 0)
        self.assertEqual(server.clean_map_settings({"islands": 12})["islands"], 12)
        self.assertEqual(server.clean_map_settings({"fill": 0.3})["fill"], 0.3)
        self.assertEqual(server.clean_map_settings({"fill": 0.949})["fill"], 0.95)
        self.assertEqual(server.clean_map_settings({"objectives": 12})["objectives"], 12)

    def test_out_of_bounds_and_wrong_types_are_refused(self):
        for raw in (None, [], {"shape": "spiral"}, {"width": 7}, {"width": 41},
                    {"height": 0}, {"islands": -1}, {"islands": 13},
                    {"fill": 0.29}, {"fill": 0.951}, {"objectives": 13},
                    {"width": 10.5}, {"width": True}, {"width": "10"},
                    {"fill": "lots"}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                server.clean_map_settings(raw)

    def test_seed_is_trimmed_and_capped(self):
        self.assertEqual(server.clean_map_settings({"seed": "  abc  "})["seed"], "abc")
        self.assertEqual(server.clean_map_settings({"seed": "x" * 50})["seed"], "x" * 40)
        self.assertIsNone(server.clean_map_settings({"seed": "   "})["seed"])
