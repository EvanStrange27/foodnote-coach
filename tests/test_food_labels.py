import base64
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import food_labels
from entries import commit, food_draft
from health_sync import schema as health_schema
import xunji


class FoodLabelTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with patch.object(xunji, "PRIVATE", Path(self.temp.name)):
            self.db = xunji.open_store()
        self.addCleanup(self.db.close)
        health_schema(self.db)
        food_labels.schema(self.db)
        self.db.execute("INSERT INTO health_device VALUES(1,'paired-device',0)")
        self.db.commit()
        self.c = xunji.Client({"food":"test-food","search":"test-search"}, self.db)
        self.uid = str(uuid4())
        self.raw = b"\xff\xd8test-crop\xff\xd9"
        self.hash = sha256(self.raw).hexdigest()
        self.label = {"id": self.uid, "revision":1, "name":"样品谷物饼", "basis":"grams", "basisKnown":True,
                      "basisAmount":100, "energyUnit":"kJ", "cropHash":self.hash,
                      "values":{"energy":1673.6,"carb":60,"protein":10,"fat":14,"sugar":8,"sodium":200,"transFat":0},
                      "measures":[{"name":"块","grams":12}], "rows":[{"name":"钠","unit":"mg","amount":200,"nrv":10}]}

    def receive(self, label=None, token="paired-device"):
        return food_labels.receive(self.db, token, {"label":label or self.label, "crop":base64.b64encode(self.raw).decode()})

    def test_sync_replay_image_lookup_and_version(self):
        with self.assertRaises(PermissionError):
            self.receive(token="unpaired")
        self.receive()
        self.receive(dict(self.label, revision=2, aliases=["样品谷物"]))
        self.assertEqual(self.receive()["revision"], 2)
        found = food_labels.search(self.db, "想吃上次的样品谷物", Path(self.temp.name))
        self.assertEqual(len(found), 1)
        self.assertEqual(Path(found[0]["裁图"]).read_bytes(), self.raw)
        self.assertAlmostEqual(found[0]["每100克"]["cal"], 400, places=4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM label_images").fetchone()[0], 1)
        with self.assertRaises(ValueError):
            self.receive(dict(self.label, revision=3, cropHash="0"*64))
        with self.assertRaises(ValueError):
            self.receive(dict(self.label, revision=3, aliases=[10]))

    def test_millilitres_servings_and_missing_mass(self):
        volume = dict(self.label, basis="ml", basisAmount=250, energyUnit="kcal")
        self.assertIsNone(food_labels.per100(volume))
        weighted = dict(volume, basisGrams=200)
        self.assertEqual(food_labels.measures(weighted)["毫升"], 0.8)
        self.assertEqual(food_labels.per100(weighted)["protein"], 5)
        self.assertIsNone(food_labels.per100(dict(weighted, basisKnown=False)))
        self.assertEqual(food_labels.measures(dict(weighted,basis="serving",basisAmount=1))["份"], 200)

    def test_deleted_label_is_hidden_and_a_stale_upload_cannot_restore_it(self):
        self.receive()
        packet = {"delete": self.uid}
        with self.assertRaises(PermissionError):
            food_labels.receive(self.db, "unpaired", packet)
        removed = {"id": self.uid, "deleted": True}
        self.assertEqual(food_labels.receive(self.db, "paired-device", packet), removed)
        self.assertEqual(food_labels.receive(self.db, "paired-device", packet), removed)
        self.assertEqual(self.receive(dict(self.label, revision=99)), removed)
        self.assertEqual(food_labels.search(self.db, self.uid), [])
        self.assertEqual(food_labels.search(self.db, self.label["name"]), [])
        with self.assertRaisesRegex(xunji.XunjiError, "未找到标签"):
            food_labels.draft_item(self.db, self.uid, 1, "块", xunji.day_now(), "lunch")
        self.assertEqual(self.db.execute("SELECT jpeg FROM label_images").fetchone()[0], self.raw)

    def test_mixed_draft_confirm_register_checkpoint_and_repeat(self):
        self.receive()
        official = {"id":"72","name":"米饭","uniquekey":"rice","units":[{"unit":"碗","gram":150}],
                    "ntr":{"cal":124,"protein":2.5,"fat":0.4,"carb":25}}
        self.c.post = Mock(side_effect=[{"foods":[official]}, {"days":[]}])
        with patch.object(food_labels,"PRIVATE",Path(self.temp.name)):
            preview = food_draft(self.c, xunji.day_now(), "练后餐", [("米饭","72",75)], [(self.uid,4,"块")])
        self.assertEqual([a.args[0] for a in self.c.post.call_args_list], ["search","food"])
        self.assertAlmostEqual(preview["合计营养"]["cal"], 93+1673.6/4.184*0.48, places=2)
        self.assertEqual(preview["食物明细"][1]["克数"],48)
        calls = []
        def post(action,payload,**kwargs):
            calls.append((action,payload))
            if action == "custom_food":
                self.assertEqual(payload["food"]["uniquekey"],self.uid)
                return {"food":payload["food"]}
            if len(calls) == 2:
                raise xunji.XunjiRejected("explicit rejection")
            return {"ok":True}
        self.c.post = post
        with self.assertRaises(xunji.XunjiRejected):
            commit(self.c,preview["草稿"])
        self.assertEqual(commit(self.c,preview["草稿"]),{"ok":True})
        self.assertEqual(commit(self.c,preview["草稿"]),{"ok":True})
        self.assertEqual([a for a,_ in calls],["custom_food","save_food","save_food"])
        meal = calls[-1][1]
        self.assertNotIn("_labels",meal)
        self.assertEqual(meal["client_request_id"],preview["草稿"])
        self.assertEqual([(f["amount"],f["unit"],f["meal_type"]) for f in meal["foods"]],[(75,"g","postworkout"),(48,"g","postworkout")])
