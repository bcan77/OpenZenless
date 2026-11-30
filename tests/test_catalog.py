"""Unit tests for character, W-Engine, Monster, NPC, and section catalog logic."""
from __future__ import annotations

import unittest

from openzenless import catalog


class TestCatalog(unittest.TestCase):
    def test_clara_vs_ookumamari_and_codename_aliases(self):
        self.assertEqual(catalog.display_name("Avatar_Female_Size01_Clara"), "Piper (Clara)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size01_OokumaMari"), "Koleda (OokumaMari)")
        self.assertEqual(catalog.display_name("Avatar_Female_Size03_Sunbringer"), "Sunbringer")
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


if __name__ == "__main__":
    unittest.main()
