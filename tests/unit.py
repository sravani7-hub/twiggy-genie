"""Local DB-level safety and simulator regressions, isolated temporary database."""
import tempfile, os, sys, time, concurrent.futures, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
TMP=tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"]=str(Path(TMP.name)/"test.sqlite")
os.environ["ORDER_STEP_SECONDS"]="1"
from twiggy import db, commerce as c
from twiggy.agent import parse, merge_search_filters
from twiggy.catalog import allergens

class SafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):db.init()
    @classmethod
    def tearDownClass(cls):db.shutdown()
    def setUp(self):
        self.p=c.Profile(city="Bengaluru",budget=500,allergens=["peanut"]).model_dump()
        self.uid=db.authenticate(db.create_user(self.p))
        self.d=c.search(self.uid,max_price=250).restaurants[0].matches[0]
        c.change_cart(self.uid,self.d.dish_id,1)
    def test_known_dish_wins_over_inferred_filters(self):
        message="I want spicy chicken biryani under ₹500."
        filters=merge_search_filters(message,parse(message),{
            "query":"spicy chicken biryani","cuisine":"Hyderabadi","restaurant_name":"Imaginary restaurant"})
        self.assertEqual(filters,{"query":"chicken biryani","max_total":500,"spice_level":4})
        uid=db.authenticate(db.create_user(c.Profile(city="Hyderabad",diet="nonveg",budget=500).model_dump()))
        matches=c.search(uid,query=filters["query"],constraints=c.Constraints(max_total=filters["max_total"],spice_level=filters["spice_level"]))
        self.assertTrue(matches.restaurants)
        self.assertTrue(all("chicken biryani" in d.name.lower() and d.price<=500 and d.spice_level>=4 for r in matches.restaurants for d in r.matches))
    def test_distinct_dataset_allergens_and_combined_exclusions(self):
        filters=parse("I want veg dum biryani under ₹500 without peanuts or dairy.")
        self.assertEqual(filters["exclude_allergens"],["dairy","peanut"])
        self.assertEqual(allergens(["tree_nut"]),{"tree nut"})
        self.assertEqual(allergens(["nuts"]),{"tree nut","peanut"})
        p=c.Profile(city="Hyderabad",diet="veg",allergens=["peanut","dairy"],budget=500).model_dump()
        uid=db.authenticate(db.create_user(p))
        filters=merge_search_filters("I want veg dum biryani under ₹500 without peanuts or dairy.",filters,{"cuisine":"veg"})
        matches=c.search(uid,query=filters["query"],constraints=c.Constraints(max_total=500,diet="veg",exclude_allergens=filters["exclude_allergens"]))
        self.assertTrue(matches.restaurants)
        dish=c.DISHES[matches.restaurants[0].matches[0].dish_id]
        self.assertTrue(c.eligible(dish,p,c.Constraints()))
        self.assertFalse(c.eligible(dish,{**p,"allergens":["nuts"]},c.Constraints()))
        self.assertFalse(c.eligible(dish.model_copy(update={"allergens":["peanut"]}),p,c.Constraints()))
        self.assertFalse(c.eligible(dish.model_copy(update={"allergens":["dairy"]}),p,c.Constraints()))
    def test_persistence_after_reconnect(self):
        email="persist-"+__import__("secrets").token_hex(8)+"@example.test"
        token=db.create_user(self.p,email=email,password="testPassword123")
        uid=db.authenticate(token)
        dish=c.search(uid,max_price=250).restaurants[0].matches[0]
        c.change_cart(uid,dish.dish_id,1)
        placed=c.place(uid,c.preview(uid).confirmation_id).order
        c.change_cart(uid,dish.dish_id,1)
        db.save_conversation(uid,[{"role":"user","text":"hello"}],{"last_order":placed.order_id})
        db.shutdown()
        db.init()
        self.assertEqual(db.authenticate(token),uid)
        self.assertEqual(db.authenticate(db.login(email,"testPassword123")),uid)
        self.assertEqual(c.orders(uid)[0].order_id,placed.order_id)
        self.assertEqual(c.view_cart(uid).items[0].dish_id,dish.dish_id)
        self.assertEqual(db.conversation(uid)[1]["last_order"],placed.order_id)
        with self.assertRaises(db.DuplicateEmail):
            db.create_user(self.p,email=email,password="testPassword123")
    def test_expiry(self):
        pr=c.preview(self.uid)
        with db.tx() as con:con.execute("UPDATE confirmations SET expires=? WHERE id=?",(time.time()-1,pr.confirmation_id))
        with self.assertRaises(c.CommerceError):c.place(self.uid,pr.confirmation_id)
    def test_concurrent_placement(self):
        pr=c.preview(self.uid)
        def attempt():
            try:return bool(c.place(self.uid,pr.confirmation_id).order)
            except c.CommerceError:return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool: results=list(pool.map(lambda _:attempt(),range(8)))
        self.assertEqual(sum(results),1)
        self.assertEqual(len(c.orders(self.uid)),1)
    def test_lifecycle(self):
        o=c.place(self.uid,c.preview(self.uid).confirmation_id).order
        for i,status in enumerate(c.STEPS):
            with db.tx() as con:con.execute("UPDATE orders SET created=? WHERE id=?",(time.time()-i-.1,o.order_id))
            self.assertEqual(c.track(self.uid,o.order_id).status,status)
        with self.assertRaises(c.CommerceError):c.cancel(self.uid,o.order_id)
    def test_profile_revalidated(self):
        pr=c.preview(self.uid)
        with db.tx() as con:con.execute("UPDATE users SET profile=? WHERE id=?",(c.Profile(city="Mumbai").model_dump_json(),self.uid))
        with self.assertRaises(c.CommerceError):c.place(self.uid,pr.confirmation_id)
    def test_allergen_missing_fails_closed(self):
        d=c.DISHES[self.d.dish_id].model_copy(update={"allergens":None})
        self.assertFalse(c.eligible(d,self.p,c.Constraints()))

if __name__=="__main__":unittest.main(verbosity=2)
