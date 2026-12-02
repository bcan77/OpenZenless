"""Unit tests for character, W-Engine, Monster, NPC, and section catalog logic."""
from __future__ import annotations

import unittest

from openzenless import catalog


class TestCatalog(unittest.TestCase):
    def test_clara_vs_ookumamari_and_codename_aliases(self):
        self.assertEqual(catalog.display_name("Avatar_Female_Size01_Clara"), "Piper (Clara)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size01_OokumaMari"), "Koleda (OokumaMari)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size03_Sunbringer"), "Eldreda (Sunbringer)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size01_CampusLead"), "Dracaene (CampusLead)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size03_Misty"), "The Storyteller (Misty)")
        self.assertEqual(catalog.display_name("Avatar_Male_Size03_SPBilly"), "Starlight - Billy (SPBilly)")

    def test_wengine_names_and_signature_owners(self):
        self.assertEqual(catalog.wengine_display_name("Weapon_S_1191"), "[S] Deep Sea Visitor — Ellen")
        self.assertEqual(catalog.wengine_display_name("Weapon_S_1201"), "[S] Zanshin Herb Case — Harumasa")
        self.assertEqual(catalog.wengine_display_name("Weapon_S_1051"), "[S] Kraken's Cradle — Yidhari")
        self.assertEqual(catalog.wengine_display_name("Weapon_A_1011"), "[A] Demara Battery Mark II — Anby")
        sig = catalog.get_agent_signature_wengine("Avatar_Male_Size02_Harumasa")
        self.assertEqual(sig, ("Weapon_S_1201", "Zanshin Herb Case"))
        sig_ellen = catalog.get_agent_signature_wengine("Avatar_Female_Size02_Ellen")
        self.assertEqual(sig_ellen, ("Weapon_S_1191", "Deep Sea Visitor"))

    def test_character_family_grouping_and_attachments(self):
        sample_idx = {
            "Avatar_Female_Size02_Ellen": {
                "prefab_blk": "a.blk",
                "mesh_blks": ["a.blk"],
                "anim_keys": [f"k{i}" for i in range(60)],
                "anim_count": 60,
            },
            "Avatar_Female_Size02_EllenCampusLead": {
                "prefab_blk": "b.blk",
                "mesh_blks": ["b.blk"],
                "anim_keys": [],
                "anim_count": 0,
            },
            "Avatar_Female_Size02_Sigrid_Traversing_Weapon": {
                "prefab_blk": "c.blk",
                "mesh_blks": ["c.blk"],
                "anim_keys": [],
                "anim_count": 0,
            },
            "Avatar_Female_Size02_Sigrid": {
                "prefab_blk": "c2.blk",
                "mesh_blks": ["c2.blk"],
                "anim_keys": [f"s{i}" for i in range(55)],
                "anim_count": 55,
            },
        }
        groups = {
            g["primary_id"]: g
            for g in catalog.build_character_tree(catalog.apply_variant_animations(sample_idx))
        }
        ellen_g = groups["Avatar_Female_Size02_Ellen"]
        self.assertEqual(ellen_g["skin_count"], 1)
        self.assertEqual(ellen_g["children"][0]["anim_inherited_from"], "Avatar_Female_Size02_Ellen")

        sigrid_g = groups["Avatar_Female_Size02_Sigrid"]
        self.assertEqual(sigrid_g["attachment_count"], 1)
        self.assertEqual(sigrid_g["children"][0]["kind"], "attachment")
        self.assertEqual(sigrid_g["children"][0]["short_label"], "Traversing Weapon (Weapon / Part)")

    def test_monsters_npcs_weapons_and_texture_sections(self):
        monsters = catalog.classify_monsters({
            "Monster_NotoriousPompey": {"anim_count": 12},
            "Monster_GoblinPro": {"anim_count": 5},
            "Monster_HollowThug": {"anim_count": 3},
        })
        self.assertEqual(monsters["Monster_NotoriousPompey"]["kind"], "boss")
        self.assertEqual(monsters["Monster_GoblinPro"]["kind"], "elite")
        self.assertEqual(monsters["Monster_HollowThug"]["kind"], "enemy")

        npcs = catalog.classify_npcs({
            "NPC_Eous": {"anim_count": 1},
            "NPC_PubSecSoldier_01": {"anim_count": 2},
            "NPC_TreasureBox_01": {},
            "NPC_1023": {},
            "NPC_TinMaster": {},
        })
        self.assertEqual(npcs["NPC_Eous"]["kind"], "bangboo_npc")
        self.assertEqual(npcs["NPC_PubSecSoldier_01"]["kind"], "combat_npc")
        self.assertEqual(npcs["NPC_TreasureBox_01"]["kind"], "object_npc")
        self.assertEqual(npcs["NPC_1023"]["kind"], "numeric")
        self.assertEqual(npcs["NPC_TinMaster"]["kind"], "named")

        wp = catalog.classify_weapons_props(
            {"Weapon_S_1191": {"blocks": ["w.blk"]}, "Belle_Glasses": {"blocks": ["b.blk"]}},
            {"MainCity_Prop_Bench": {"blocks": ["p.blk"]}},
        )
        self.assertEqual(wp["Weapon_S_1191"]["group_label"], "W-Engines — S-Rank")
        self.assertEqual(wp["Weapon_S_1191"]["wengine_owner"], "Ellen")
        self.assertEqual(wp["Belle_Glasses"]["group_label"], "Belle Accessories")
        self.assertEqual(wp["MainCity_Prop_Bench"]["group_label"], "Props — Main City")

        self.assertTrue(catalog.is_texture_section("UI/Portraits"))
        self.assertFalse(catalog.is_texture_section("CameraAnim/SubtitleJSON"))
        self.assertFalse(catalog.is_texture_section("VoiceBlocks/JP"))

    def test_v34_characters_wengines_and_robin_family(self):
        self.assertEqual(catalog.CHAR_FULL_NAMES["Lindverne"], "Lindverne Sunbringer")
        self.assertEqual(catalog.CHAR_FULL_NAMES["Misty"], "The Storyteller")
        for codename in ("Kafka", "Robin", "Misty"):
            self.assertIn(codename, catalog.CHAR_FULL_NAMES)

        self.assertEqual(catalog.wengine_display_name("Weapon_S_1601"), "[S] 1601 — Sunbringer")
        self.assertEqual(catalog.wengine_display_name("Weapon_S_1651"), "[S] 1651 — Kafka")
        self.assertEqual(catalog.wengine_display_name("Weapon_S_1661"), "[S] 1661 — Robin")

        sample_idx = {
            "Avatar_Female_Size02_Robin": {
                "prefab_blk": "r1.blk",
                "mesh_blks": ["r1.blk"],
                "anim_keys": [f"k{i}" for i in range(98)],
                "anim_count": 98,
            },
            "Avatar_Female_Size02_RobinCosmic": {
                "prefab_blk": "r2.blk",
                "mesh_blks": ["r2.blk"],
                "anim_keys": [f"c{i}" for i in range(83)],
                "anim_count": 83,
            },
            "Avatar_Female_Size02_Robin_Weapon": {
                "prefab_blk": "r3.blk",
                "mesh_blks": ["r3.blk"],
                "anim_keys": [],
                "anim_count": 0,
            },
            "Avatar_Female_Size02_Robin_Cosmic_Weapon": {
                "prefab_blk": "r4.blk",
                "mesh_blks": ["r4.blk"],
                "anim_keys": [],
                "anim_count": 0,
            },
        }
        groups = {
            g["primary_id"]: g
            for g in catalog.build_character_tree(catalog.apply_variant_animations(sample_idx))
        }
        robin_g = groups["Avatar_Female_Size02_Robin"]
        self.assertEqual(robin_g["skin_count"], 1)
        self.assertEqual(robin_g["attachment_count"], 2)
        by_id = {ch["id"]: ch for ch in robin_g["children"]}
        self.assertEqual(by_id["Avatar_Female_Size02_RobinCosmic"]["kind"], "variant")
        self.assertEqual(by_id["Avatar_Female_Size02_Robin_Weapon"]["kind"], "attachment")
        self.assertEqual(by_id["Avatar_Female_Size02_Robin_Cosmic_Weapon"]["kind"], "attachment")
        self.assertFalse(robin_g["is_multi_persona"])
        self.assertEqual(robin_g["group_label"], "Robin")
        t_lvl1 = {n["id"]: n for n in robin_g["tree_children"]}
        self.assertIn("Avatar_Female_Size02_RobinCosmic", t_lvl1)
        self.assertIn("Avatar_Female_Size02_Robin_Weapon", t_lvl1)
        self.assertEqual(
            [c["id"] for c in t_lvl1["Avatar_Female_Size02_RobinCosmic"]["tree_children"]],
            ["Avatar_Female_Size02_Robin_Cosmic_Weapon"],
        )
        self.assertEqual(
            t_lvl1["Avatar_Female_Size02_RobinCosmic"]["tree_children"][0]["tree_label"],
            "Weapon (Weapon / Part)",
        )

    def test_sunbringer_trio_family_grouping(self):
        sample_idx = {
            "Avatar_Female_Size03_Sunbringer": {
                "prefab_blk": "s1.blk", "mesh_blks": ["s1.blk"],
                "anim_keys": [f"e{i}" for i in range(111)], "anim_count": 111,
            },
            "Avatar_Female_Size03_SunbringerMoonlit": {
                "prefab_blk": "s2.blk", "mesh_blks": ["s2.blk"],
                "anim_keys": [f"em{i}" for i in range(95)], "anim_count": 95,
            },
            "Avatar_Female_Size03_Sunbringer_Weapon": {
                "prefab_blk": "s3.blk", "mesh_blks": ["s3.blk"],
                "anim_keys": [], "anim_count": 0,
            },
            "Avatar_Female_Size02_Lindverne": {
                "prefab_blk": "l1.blk", "mesh_blks": ["l1.blk"],
                "anim_keys": [f"l{i}" for i in range(82)], "anim_count": 82,
            },
            "Avatar_Female_Size02_LindverneMoonlit": {
                "prefab_blk": "l2.blk", "mesh_blks": ["l2.blk"],
                "anim_keys": [f"lm{i}" for i in range(4)], "anim_count": 4,
            },
            "Avatar_Female_Size02_Lindverne_Weapon": {
                "prefab_blk": "l3.blk", "mesh_blks": ["l3.blk"],
                "anim_keys": [], "anim_count": 0,
            },
            "Avatar_Female_Size01_CampusLead": {
                "prefab_blk": "d1.blk", "mesh_blks": ["d1.blk"],
                "anim_keys": [f"d{i}" for i in range(87)], "anim_count": 87,
            },
            "Avatar_Female_Size01_CampusLeadMoonlit": {
                "prefab_blk": "d2.blk", "mesh_blks": ["d2.blk"],
                "anim_keys": [f"dm{i}" for i in range(4)], "anim_count": 4,
            },
            "Avatar_Female_Size01_CampusLead_Weapon": {
                "prefab_blk": "d3.blk", "mesh_blks": ["d3.blk"],
                "anim_keys": [], "anim_count": 0,
            },
        }
        groups = {
            g["primary_id"]: g
            for g in catalog.build_character_tree(catalog.apply_variant_animations(sample_idx))
        }
        self.assertEqual(list(groups.keys()), ["Avatar_Female_Size03_Sunbringer"])
        sb = groups["Avatar_Female_Size03_Sunbringer"]
        self.assertEqual(sb["family_display"], "Sunbringer")
        self.assertEqual(sb["display"], "Eldreda (Sunbringer)")
        self.assertEqual(sb["alt_count"], 2)
        self.assertEqual(sb["skin_count"], 3)
        self.assertEqual(sb["attachment_count"], 3)
        self.assertEqual(len(sb["member_ids"]), 9)

        by_id = {ch["id"]: ch for ch in sb["children"]}
        self.assertEqual(by_id["Avatar_Female_Size03_SunbringerMoonlit"]["short_label"], "Moonlit")
        self.assertEqual(by_id["Avatar_Female_Size03_Sunbringer_Weapon"]["short_label"], "Weapon (Weapon / Part)")
        self.assertEqual(by_id["Avatar_Female_Size02_Lindverne"]["short_label"], "Lindverne (Alt Form)")
        self.assertEqual(by_id["Avatar_Female_Size01_CampusLead"]["short_label"], "Dracaene (CampusLead) (Alt Form)")
        self.assertEqual(by_id["Avatar_Female_Size02_LindverneMoonlit"]["short_label"], "Lindverne — Moonlit")
        self.assertEqual(by_id["Avatar_Female_Size01_CampusLeadMoonlit"]["short_label"], "Dracaene — Moonlit")
        self.assertEqual(by_id["Avatar_Female_Size02_Lindverne_Weapon"]["short_label"], "Lindverne — Weapon (Weapon / Part)")
        self.assertEqual(by_id["Avatar_Female_Size01_CampusLead_Weapon"]["short_label"], "Dracaene — Weapon (Weapon / Part)")

        self.assertEqual(catalog.char_full_name("Avatar_Female_Size03_Sunbringer"), "Eldreda Sunbringer")
        self.assertEqual(catalog.char_full_name("Avatar_Female_Size02_Lindverne"), "Lindverne Sunbringer")
        self.assertEqual(catalog.char_full_name("Avatar_Female_Size01_CampusLead"), "Dracaene Sunbringer")

        self.assertTrue(sb["is_multi_persona"])
        self.assertEqual(sb["group_label"], "Sunbringer(s)")
        personas = sb["tree_children"]
        self.assertEqual(
            [(p["id"], p["tree_label"]) for p in personas],
            [
                ("Avatar_Female_Size03_Sunbringer", "Eldreda Sunbringer"),
                ("Avatar_Female_Size02_Lindverne", "Lindverne Sunbringer"),
                ("Avatar_Female_Size01_CampusLead", "Dracaene Sunbringer"),
            ],
        )
        self.assertEqual(
            [c["tree_label"] for c in personas[0]["tree_children"]],
            ["Eldreda (Casual)", "Eldreda — Weapon"],
        )
        self.assertEqual(
            [c["tree_label"] for c in personas[1]["tree_children"]],
            ["Lindverne (Casual)", "Lindverne — Weapon"],
        )
        self.assertEqual(
            [c["tree_label"] for c in personas[2]["tree_children"]],
            ["Dracaene (Casual)", "Dracaene — Weapon"],
        )

        # Standard alt-form sub-skin nesting (Aria -> Aria Robot -> Note)
        aria_idx = {
            "Avatar_Female_Size01_AriaIdol": {
                "prefab_blk": "a1.blk", "mesh_blks": ["a1.blk"],
                "anim_keys": [f"a{i}" for i in range(125)], "anim_count": 125,
            },
            "Avatar_Female_Size01_AriaRobot": {
                "prefab_blk": "a2.blk", "mesh_blks": ["a2.blk"],
                "anim_keys": [f"r{i}" for i in range(42)], "anim_count": 42,
            },
            "Avatar_Female_Size01_AriaRobotNote": {
                "prefab_blk": "a3.blk", "mesh_blks": ["a3.blk"],
                "anim_keys": [], "anim_count": 0,
            },
        }
        aria_g = catalog.build_character_tree(catalog.apply_variant_animations(aria_idx))[0]
        self.assertEqual(len(aria_g["tree_children"]), 1)
        robot_node = aria_g["tree_children"][0]
        self.assertEqual(robot_node["id"], "Avatar_Female_Size01_AriaRobot")
        self.assertEqual(
            [(c["id"], c["tree_label"]) for c in robot_node["tree_children"]],
            [("Avatar_Female_Size01_AriaRobotNote", "Note")],
        )


if __name__ == "__main__":
    unittest.main()
