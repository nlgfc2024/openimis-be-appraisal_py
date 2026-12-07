import copy
import importlib
import json
import os
from unittest.mock import patch

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from appraisal.apps import APPRAISAL_RIGHTS, DEFAULT_CONFIG, AppraisalConfig
from appraisal.config import validate_config, validate_programmes
from core.models import ModuleConfiguration

PROGRAMME = {
    "description": "Urban MEP desk appraisal",
    "source_types": ["kobo"],
    "round": "2026-R1",
    "eligibility": [
        {"key": "youth_age", "label": "Youth aged 18-35", "field": "dob",
         "strategy": "AgeRangeValidationStrategy", "params": {"min": 18, "max": 35}},
        {"key": "co_financing", "label": "Minimum 30% co-financing", "strategy": None},
    ],
    "scoring": {
        "normalise_to": 100,
        "components": [
            {"key": "turnover", "label": "Annual turnover", "field": "turnover_past_12m_mwk", "weight": 15,
             "scoring": {"type": "numeric_bands", "bands": [{"min": 5000001, "points": 15}]}},
        ],
    },
    "shortlist": {
        "places": 1200,
        "selection_strategy": {"source": "SELF", "spillover": False, "quotas": [
            {"key": city, "count": count, "when": [
                {"derived": "location_code", "answer": "biz_city", "location_type": "R", "value": code}]}
            for city, code, count in (("blantyre", "325", 526), ("zomba", "ZA", 104), ("lilongwe", "LL", 401),
                                      ("mzuzu", "MZ", 169))]},
        "individual_field": "umep_2026_r1_desk_appraisal",
    },
}


def _with(path, value):
    """PROGRAMME with the value at ``path`` (keys and list indexes) replaced, or removed when value is ...."""
    programme = copy.deepcopy(PROGRAMME)
    target = programme
    for step in path[:-1]:
        target = target[step]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return {"UMEP": programme}


def _percentage_quota(percentage):
    """PROGRAMME with Blantyre's quota as ``percentage`` of the places instead of a count."""
    programmes = _with(["shortlist", "selection_strategy", "quotas", 0, "count"], ...)
    programmes["UMEP"]["shortlist"]["selection_strategy"]["quotas"][0]["percentage"] = percentage
    return programmes


class ProgrammeConfigTest(SimpleTestCase):
    def assertRejected(self, programmes, message):
        with self.assertRaises(ValidationError) as exc:
            validate_programmes(programmes)
        self.assertIn(message, exc.exception.messages)

    def test_default_and_complete_configs_are_valid(self):
        validate_config(DEFAULT_CONFIG)
        validate_programmes({"UMEP": PROGRAMME})
        validate_programmes({"UMEP": {"source_types": ["kobo"], "round": "R1"}})

    def test_programmes_must_be_an_object(self):
        self.assertRejected([], "programmes must be an object keyed by programme code.")

    def test_programme_requirements(self):
        cases = [
            (_with(["source_types"], []), "programmes.UMEP.source_types must be a non-empty list of source keys."),
            (_with(["round"], ...), "programmes.UMEP.round must be a non-empty string."),
            (_with(["colour"], "red"), "programmes.UMEP has unsupported keys: colour."),
        ]
        for programmes, message in cases:
            with self.subTest(message=message):
                self.assertRejected(programmes, message)

    def test_eligibility_items(self):
        duplicate = _with(["round"], "R1")
        duplicate["UMEP"]["eligibility"].append({"key": "youth_age", "label": "Again", "strategy": None})
        cases = [
            (_with(["eligibility", 0, "key"], "Youth Age"),
             "programmes.UMEP.eligibility[0].key must be lower case letters, digits and _, starting with a letter."),
            (duplicate, "programmes.UMEP.eligibility[2].key 'youth_age' is used twice."),
            (_with(["eligibility", 0, "field"], ...),
             "programmes.UMEP.eligibility[0].field is required when a strategy pre-fills the item."),
            (_with(["eligibility", 0, "params"], [18, 35]), "programmes.UMEP.eligibility[0].params must be an object."),
            (_with(["eligibility", 1, "label"], " "), "programmes.UMEP.eligibility[1].label must be a non-empty string."),
        ]
        for programmes, message in cases:
            with self.subTest(message=message):
                self.assertRejected(programmes, message)

    def test_scoring_and_shortlist(self):
        cases = [
            (_with(["scoring", "components"], []), "programmes.UMEP.scoring.components must be a non-empty list."),
            (_with(["scoring", "components", 0, "weight"], 0),
             "programmes.UMEP.scoring.components[0].weight must be a positive number."),
            (_with(["shortlist", "places"], 0),
             "programmes.UMEP.shortlist.places must be a positive whole number: the round's shortlist places."),
            (_with(["shortlist", "selection_strategy", "quotas", 0, "count"], 0),
             "programmes.UMEP.shortlist.selection_strategy: enrolment_ranking.selection_strategy.quotas[0].count "
             "must be a positive integer."),
            (_with(["shortlist", "per_city"], {"Zomba": 1}),
             "programmes.UMEP.shortlist has unsupported keys: per_city."),
            (_with(["shortlist", "places"], 1000),
             "programmes.UMEP.shortlist.selection_strategy quotas add up to 1200 places, more than the 1000 places."),
            # Blantyre's 526 as 50% of 1200 is 600, so 600 + 104 + 401 + 169
            (_percentage_quota(50),
             "programmes.UMEP.shortlist.selection_strategy quotas add up to 1274 places, more than the 1200 places."),
        ]
        for programmes, message in cases:
            with self.subTest(message=message):
                self.assertRejected(programmes, message)

    def test_the_outcome_field_is_the_programmes_own(self):
        """It is written to every ranked individual, so it can't be a registry field such as national_id."""
        message = ("programmes.UMEP.shortlist.individual_field must be a lowercase name starting with 'umep_', e.g. "
                   "'umep_2026_r1_desk_appraisal': it is written to every ranked individual, so it can't be a "
                   "registry field.")
        for field in ("national_id", "first_name", "umep_", "UMEP_2026_r1", "umep-2026", "", ["umep_x"]):
            with self.subTest(field=field):
                self.assertRejected(_with(["shortlist", "individual_field"], field), message)
        validate_programmes(_with(["shortlist", "individual_field"], "umep_2027_r2_desk_appraisal"))

    def test_every_problem_is_reported(self):
        programmes = _with(["round"], "")
        programmes["UMEP"]["source_types"] = "kobo"
        with self.assertRaises(ValidationError) as exc:
            validate_programmes(programmes)
        self.assertEqual(len(exc.exception.messages), 2)

    def test_a_list_or_object_is_reported_not_raised(self):
        """A value of the wrong type is an error message, not a TypeError at start."""
        item = {"key": "rule", "label": "Rule", "field": "biz_city"}
        cases = [
            ({**item, "check": ["co_financing"]}, "programmes.UMEP.eligibility[0].check must be one of: "
                                                  "co_financing, youth_ownership."),
            ({**item, "check": {"name": "co_financing"}}, "programmes.UMEP.eligibility[0].check must be one of: "
                                                          "co_financing, youth_ownership."),
        ]
        for eligibility, message in cases:
            with self.subTest(message=message):
                self.assertRejected(_with(["eligibility"], [eligibility]), message)
        with patch("location.apps.LocationConfig.location_types", ["R", "D"]):
            self.assertRejected(_with(["eligibility"], [{**item, "strategy": None, "location_type": ["R"]}]),
                                "programmes.UMEP.eligibility[0].location_type must be one of: R, D.")
        self.assertRejected(_with(["inputs"], {"months": {"derive": ["months_since"], "field": "start"}}),
                            "programmes.UMEP.inputs.months.derive must be one of: all_answered, document_stored, "
                            "months_since.")

    def test_rights_must_be_lists_of_codes(self):
        with self.assertRaisesMessage(ValidationError, "gql_query_appraisal_perms must be a list of right codes"):
            validate_config({**DEFAULT_CONFIG, "gql_query_appraisal_perms": 220001})


class AppraisalConfigLoadTest(SimpleTestCase):
    def setUp(self):
        saved = {name: getattr(AppraisalConfig, name) for name in [*DEFAULT_CONFIG, "config_error"]}
        self.addCleanup(lambda: [setattr(AppraisalConfig, name, value) for name, value in saved.items()])

    def test_loads_programmes_and_rights(self):
        AppraisalConfig._load_config({**DEFAULT_CONFIG, "programmes": {"UMEP": PROGRAMME}})

        self.assertEqual(AppraisalConfig.programme("UMEP")["round"], "2026-R1")
        self.assertIsNone(AppraisalConfig.programme("PWP"))
        self.assertEqual(AppraisalConfig.gql_query_appraisal_perms, ["220001"])

    def test_an_invalid_configuration_fails_at_start(self):
        with self.assertRaises(ValidationError):
            AppraisalConfig._load_config({**DEFAULT_CONFIG, "programmes": {"UMEP": {}}})


class ModuleConfigurationSaveTest(TestCase):
    def test_invalid_configuration_is_rejected_on_save(self):
        instance = ModuleConfiguration(module="appraisal", layer="be", version="test",
                                       config=json.dumps({"programmes": {"UMEP": {"round": "R1"}}}))
        with self.assertRaises(ValidationError) as exc:
            instance.save()
        self.assertIn("programmes.UMEP.source_types must be a non-empty list of source keys.",
                      exc.exception.message_dict["config"])
        self.assertFalse(ModuleConfiguration.objects.filter(module="appraisal").exists())

    def test_valid_configuration_is_saved(self):
        with patch("core.models.base.transaction.on_commit"):
            ModuleConfiguration(module="appraisal", layer="be", version="test",
                                config=json.dumps({"programmes": {"UMEP": PROGRAMME}})).save()
        self.assertTrue(ModuleConfiguration.objects.filter(module="appraisal").exists())


class ReadySavedConfigurationTest(TestCase):
    """ready() reads the saved row itself: a broken row disables the programmes and is reported, the backend starts."""

    def setUp(self):
        saved = {name: getattr(AppraisalConfig, name) for name in DEFAULT_CONFIG}
        self.addCleanup(lambda: [setattr(AppraisalConfig, name, value) for name, value in saved.items()])
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("NO_DATABASE", None)
        self.app = apps.get_app_config("appraisal")

    def _store(self, config):
        # Written as fixtures or QuerySet updates can, without the save-time check
        row = ModuleConfiguration(module="appraisal", layer="be", version="test", config="{}")
        ModuleConfiguration.objects.bulk_create([row])
        ModuleConfiguration.objects.filter(module="appraisal").update(config=config)

    def assertDisabled(self, message):
        with self.assertLogs("appraisal.apps", level="ERROR") as logs:
            self.app.ready()
        self.assertIn(message, logs.output[0])
        self.assertEqual(AppraisalConfig.programmes, {})
        self.assertIn(message, AppraisalConfig.config_error)
        with self.assertRaisesMessage(ValidationError, f"appraisal.not_configured: {AppraisalConfig.config_error}"):
            AppraisalConfig.check_configured()

    def test_a_malformed_saved_row_disables_the_programmes(self):
        for config, message in (("[]", "must be a JSON object"), ("null", "must be a JSON object"),
                                ("{bad", "is not valid JSON")):
            with self.subTest(config=config):
                ModuleConfiguration.objects.filter(module="appraisal").delete()
                self._store(config)
                self.assertDisabled(message)

    def test_an_invalid_saved_programme_disables_the_programmes(self):
        self._store(json.dumps({"programmes": {"UMEP": {"round": "R1"}, "PWP": PROGRAMME}}))
        self.assertDisabled("programmes.UMEP.source_types")
        # Rights fall back to the defaults, not to the broken row's
        self.assertEqual(AppraisalConfig.gql_query_appraisal_perms, DEFAULT_CONFIG["gql_query_appraisal_perms"])

    def test_any_error_loading_the_saved_row_disables_the_programmes(self):
        """Not only an invalid row: e.g. an enrolment older than openimis-be-enrolment_py#14 raises ImportError."""
        self._store(json.dumps({"programmes": {"UMEP": PROGRAMME}}))
        failure = ImportError("cannot import name 'allocate_places' from 'enrolment.ranking'")
        with patch("appraisal.config.validate_config", side_effect=[failure, None]):
            self.assertDisabled("ImportError: cannot import name 'allocate_places'")

    def test_a_valid_saved_row_is_loaded_and_no_row_gives_the_defaults(self):
        self._store(json.dumps({"programmes": {"UMEP": PROGRAMME}}))
        self.app.ready()
        self.assertEqual(AppraisalConfig.programme("UMEP")["round"], "2026-R1")
        self.assertIsNone(AppraisalConfig.config_error)
        AppraisalConfig.check_configured()
        ModuleConfiguration.objects.filter(module="appraisal").delete()
        self.app.ready()
        self.assertEqual(AppraisalConfig.programmes, {})


class RightCodesTest(SimpleTestCase):
    def test_no_other_module_defaults_to_an_appraisal_right(self):
        """The 220000 block is reserved for appraisal; another module's default rights must not reuse it."""
        clashes = []
        for app in apps.get_app_configs():
            if app.name == "appraisal":
                continue
            try:
                module = importlib.import_module(f"{app.name}.apps")
            except ImportError:
                continue
            for config_name in ("DEFAULT_CONFIG", "DEFAULT_CFG"):
                config = getattr(module, config_name, None)
                if not isinstance(config, dict):
                    continue
                for key, value in config.items():
                    codes = value if isinstance(value, (list, tuple)) else [value]
                    clashes += [f"{app.name}.{key}={code}" for code in codes
                                if str(code).isdigit() and int(code) in APPRAISAL_RIGHTS]
        self.assertEqual(clashes, [])

    def test_rights_are_the_reserved_block(self):
        self.assertEqual(list(APPRAISAL_RIGHTS), list(range(220001, 220008)))
