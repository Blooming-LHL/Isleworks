import unittest

from isleworks.domain import CreditIntent, DailyIntent, ScenarioConfig, Net, Order, CraftProject, Plan
from isleworks.engine.preconditions import validate_today, DecisionError
from isleworks.agents import build_context
from isleworks.engine import init_world, step_day


class V02EngineTests(unittest.TestCase):
    def test_abundance_production_all_specialties_net_and_shock(self):
        for abundance in (40, 60, 80, 100, 120):
            for resident, base in (("r1", 750), ("r3", 500)):
                for has_net in (False, True):
                    for shock in (False, True):
                        with self.subTest(abundance=abundance, resident=resident, net=has_net, shock=shock):
                            config = ScenarioConfig.v02(residents=3, fishing_abundance_percent=abundance, shock_enabled=shock)
                            state = init_world(config)
                            state.day = 14 if shock else 0
                            if has_net:
                                state.nets["n"] = Net("n", resident, 50)
                            result = step_day(state, (DailyIntent(resident, state.day+1, ("fish","rest","rest","rest")),), config)
                            event = next(e for e in result.events if e.kind == "fish" and e.actor == resident)
                            expected = base * abundance * (50 if shock else 100) * (6 if has_net else 5) // 50000
                            self.assertEqual(event.data["deltas"][resident]["fish"], expected)
                            self.assertEqual(base * abundance * (50 if shock else 100) * (6 if has_net else 5) % 50000, 0)
        for abundance in (40, 60):
            with self.assertRaises(ValueError):
                ScenarioConfig.v01(fishing_abundance_percent=abundance)

    def test_v02_legacy_shape_and_stamina(self):
        old = init_world(ScenarioConfig.v01(residents=1))
        self.assertNotIn("stamina", old.to_dict()["residents"]["r1"])
        state = init_world(ScenarioConfig.v02(residents=1))
        self.assertEqual(state.residents["r1"].stamina, 10000)
        self.assertEqual(state.to_dict()["rules_version"], "0.2.0")

    def test_request_is_funded_next_day_from_real_balance(self):
        config = ScenarioConfig.v02(residents=2, initial_fish_units=3000)
        state = init_world(config)
        first = step_day(state, (DailyIntent("r1", 1, credit=CreditIntent("request", 500, 1000)), DailyIntent("r2", 1)), config)
        request_id = next(iter(first.state.loan_requests))
        second = step_day(first.state, (DailyIntent("r1", 2), DailyIntent("r2", 2, credit=CreditIntent("accept", request_id=request_id))), config)
        self.assertEqual(len(second.state.contracts), 1)
        self.assertEqual(second.state.contracts[next(iter(second.state.contracts))].interest, 50)


    def test_fractional_shortage_and_weak_labor_affect_next_day(self):
        config=ScenarioConfig.v02(residents=3)
        state=init_world(config);state.residents["r3"].fish=900
        day1=step_day(state,(DailyIntent("r3",1),),config).state
        self.assertEqual(day1.residents["r3"].stamina,9600)
        self.assertEqual(state.residents["r3"].stamina,10000)
        day1.residents["r3"].stamina=4000;day1.residents["r3"].fish=0
        intent=DailyIntent("r3",2,("fish",)*4)
        with self.assertRaises(DecisionError):
            validate_today(Plan("p","r3",2,"eat",(intent,)),build_context(config,day1,"r3"))
        commit=step_day(day1,(intent,),config)
        self.assertEqual(commit.state.residents["r3"].stamina,6000)
        self.assertEqual(commit.state.residents["r3"].fish,200)
        self.assertEqual(sum(e.kind=="fish" and e.actor=="r3" for e in commit.events),3)
        self.assertEqual(sum(e.kind=="labor_not_executed" for e in commit.events),1)

    def test_three_days_without_food_exit_but_first_day_can_work(self):
        config=ScenarioConfig.v02(residents=1,initial_fish_units=0)
        state=init_world(config)
        for day,expected in [(1,6000),(2,2000),(3,0)]:
            state=step_day(state,(DailyIntent("r1",day),),config).state
            self.assertEqual(state.residents["r1"].stamina,expected)
        self.assertFalse(state.residents["r1"].active)

    def test_noncontiguous_cross_day_craft_charges_material_once(self):
        config=ScenarioConfig.v02(residents=3);state=init_world(config)
        sequence=[("gather","fish","gather","fish"),("fish","craft","fish","craft"),("craft","craft","fish","fish")]
        commits=[]
        for day,labor in enumerate(sequence,1):
            intent=DailyIntent("r3",day,labor)
            validate_today(Plan(f"p{day}","r3",day,"invest",(intent,)),build_context(config,state,"r3"))
            commit=step_day(state,(intent,),config);state=commit.state;commits.append(commit)
        self.assertEqual(commits[1].state.craft_projects["r3"].progress,2)
        self.assertEqual(state.craft_projects,{})
        self.assertEqual(state.residents["r3"].fish,560)
        self.assertEqual(state.residents["r3"].fiber,0)
        self.assertEqual(next(iter(state.nets.values())).durability,48)
        self.assertEqual(sum(e.data.get("deltas",{}).get("r3",{}).get("fiber",0) for c in commits for e in c.events if e.kind=="craft_started"),-4)

    def test_crafter_finishes_in_two_separate_blocks(self):
        config=ScenarioConfig.v02();state=init_world(config);state.residents["r5"].fiber=4
        commit=step_day(state,(DailyIntent("r5",1,("craft","fish","craft","fish")),),config)
        self.assertEqual(len(commit.state.nets),1)
        self.assertEqual(next(iter(commit.state.nets.values())).durability,49)
        self.assertEqual(commit.state.residents["r5"].fish,880)

    def test_fresh_v02_net_can_trade_before_production(self):
        config=ScenarioConfig.v02(residents=2,initial_fish_units=3000);state=init_world(config)
        state.nets["tool"]=Net("tool","r1",50)
        sell=Order("sell","r1","sell","net",1,200,("tool",));buy=Order("buy","r2","buy","net",1,200)
        commit=step_day(state,(DailyIntent("r1",1,orders=(sell,)),DailyIntent("r2",1,("fish",)*4,(buy,))),config)
        self.assertEqual(commit.state.nets["tool"].owner,"r2")
        self.assertEqual(commit.state.nets["tool"].durability,46)
        self.assertEqual(commit.state.residents["r2"].fish,4680)

    def test_project_and_intent_types_are_strict(self):
        with self.assertRaises(ValueError):CraftProject("p","r1",1.5,4)
        with self.assertRaises(ValueError):DailyIntent("r1",1,credit={})


if __name__ == "__main__":
    unittest.main()
