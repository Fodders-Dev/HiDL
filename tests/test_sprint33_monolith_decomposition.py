import ast
from contextlib import asynccontextmanager
import datetime
import importlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from db.repos import (
    calendar_repo,
    common as repo_common,
    day_agent_repo,
    day_plan_repo,
    household_repo,
    inbox_repo,
    karma_pulse_repo,
    life_vault_repo,
    mcp_auth_repo,
    nutrition_repo,
    pantry_repo,
    planning_repo,
    recipes_repo,
    routines_repo,
    users_repo,
    wardrobe_repo,
    weights_repo,
    wellness_repo,
)
from handlers import kitchen as kitchen_handler
from handlers import kitchen_common, kitchen_shop
from scheduler import reminder as reminder_mod
from scheduler.reminder import ReminderScheduler
from services import (
    fitness_nutrition,
    inbox_dialog,
    inbox_service,
    kitchen_ai,
    kitchen_recipes,
)
from utils.user import ensure_user


ROOT = pathlib.Path(__file__).resolve().parents[1]

FACADE_FILES = [
    "db/database.py",
    "scheduler/reminder.py",
    "mcp_server/tools.py",
    "services/pulse_service.py",
    "services/calendar_service.py",
    "services/day_agent_service.py",
    "services/fitness_nutrition.py",
    "services/kitchen_ai.py",
    "handlers/kitchen.py",
    "services/inbox_parser.py",
    "services/inbox_service.py",
]

NEW_SUBMODULE_FILES = [
    # M1
    "db/schema_core.py",
    "db/schema_life_os.py",
    "db/migrations.py",
    "db/seeds.py",
    "scheduler/jobs_core.py",
    "scheduler/jobs_routines.py",
    "scheduler/jobs_wellness.py",
    "scheduler/jobs_proactive.py",
    "mcp_server/tools_common.py",
    "mcp_server/tools_read.py",
    "mcp_server/tools_write.py",
    "mcp_server/tools_life.py",
    "mcp_server/tools_registry.py",
    # M2
    "services/pulse_slots.py",
    "services/pulse_cards.py",
    "services/pulse_checkins.py",
    "services/pulse_engine.py",
    "services/calendar_ics.py",
    "services/calendar_gcal.py",
    "services/calendar_events.py",
    "services/calendar_alerts.py",
    "services/day_agent_windows.py",
    "services/day_agent_planner.py",
    "services/day_agent_playbooks.py",
    "services/day_agent_actions.py",
    # M3
    "services/nutrition_catalog.py",
    "services/nutrition_labels.py",
    "services/nutrition_meal_parser.py",
    "services/fitness_scale.py",
    "services/fitness_workouts.py",
    "services/kitchen_recipes.py",
    "services/kitchen_meal_plan.py",
    "services/kitchen_adapt_chef.py",
    "services/kitchen_cart.py",
    "services/kitchen_recipe_import.py",
    # M4
    "handlers/kitchen_common.py",
    "handlers/kitchen_shop.py",
    "handlers/kitchen_recipes.py",
    "handlers/kitchen_cooking.py",
    "handlers/kitchen_mealplan.py",
    "handlers/kitchen_fridge.py",
    "handlers/kitchen_import_chef.py",
    # M5
    "services/inbox_temporal.py",
    "services/inbox_signals.py",
    "services/inbox_cleaners.py",
    "services/inbox_guardrails.py",
    "services/inbox_offline_llm.py",
    "services/inbox_meal_stt.py",
    "services/inbox_persist_core.py",
    "services/inbox_persist_life.py",
    "services/inbox_dialog.py",
    "services/inbox_queries_food.py",
    "services/inbox_queries.py",
    "services/inbox_actions.py",
    "services/inbox_pipeline.py",
]

SPRINT32_SIBLING_FILES = [
    "scheduler/helpers.py",
    "services/pulse_copy.py",
    "services/kitchen_matching.py",
    "services/inbox_formatting.py",
    "services/inbox_pantry_helpers.py",
    "services/inbox_rollback.py",
]

SPEC_SECTION2_SYMBOLS: dict[str, list[str]] = {
    "services.inbox_service": [
        "InboxProcessOutcome",
        "KIND_LABELS",
        "_DIALOG_HISTORY",
        "_DIALOG_TTL_SEC",
        "_build_query_response",
        "_build_stt_prompt_hint",
        "_get_recent_context",
        "_persist_meal_item",
        "_persist_parsed_items",
        "_resolve_pantry_qty_unit",
        "build_inbox_keyboard",
        "capture_and_process_text",
        "capture_and_process_voice",
        "clear_dialog_history",
        "commit_pending_meal",
        "confirm_inbox_action",
        "delete_inbox_action",
        "fitness_nutrition",
        "reclassify_inbox_action",
        "record_active_recipe_context",
        "reject_inbox_action",
        "rename_inbox_action",
        "render_food_suggestions",
        "render_inbox_summary",
        "resolve_clarification_action",
        "retry_inbox_parse",
        "retry_inbox_stt",
        "stt",
        "undo_inbox_message",
        "analyze_inbox_text",
        "_analyze_and_persist_inner",
        "default_llm_client",
        "repo",
    ],
    "handlers.kitchen": [
        "router",
        "CartImportState",
        "FridgeExpiryState",
        "RecipeEditState",
        "RecipeImportState",
        "RECIPES_FILE",
        "_ADAPTED_RECIPES",
        "_CART_ALBUM_BUFFERS",
        "_COOK_LOG_BASE",
        "_SHARED_COOKED_MEALS",
        "_build_expired_triage_payload",
        "_build_fridge_payload",
        "_diet_label",
        "_find_user_pantry_item",
        "_get_meal_profile",
        "_h",
        "_merge_cart_previews",
        "_parse_amount_unit",
        "_parse_expires",
        "_recipe_allowed_for_profile",
        "_recipe_button_text",
        "_render_ai_recipes_list",
        "_render_meal_plan_payload",
        "_render_recipe_card_payload",
        "_render_shoplist",
        "_store_adapted_recipe",
        "adapt_apply_cb",
        "adapt_recipe_cb",
        "addrecipe_cmd",
        "ai_chef_save_recipe",
        "ai_chef_suggest",
        "ai_chef_view_recipe",
        "almost_ready_recipes",
        "build_kitchen_home_payload",
        "cart_import_confirm",
        "cart_import_start",
        "cart_import_text",
        "cook_and_log_adapted_commit",
        "cook_and_log_commit",
        "cook_commit",
        "cook_edit_logged_portion_cb",
        "export_shoplist",
        "fridge_audit_all_ok_cb",
        "fridge_audit_cb",
        "fridge_audit_empty_cb",
        "fridge_audit_ok_cb",
        "fridge_clean_expired",
        "fridge_expired_clear_do_cb",
        "fridge_expired_extend_cb",
        "fridge_expired_remove_one_cb",
        "fridge_expired_triage_cb",
        "fridge_expiring_view",
        "fridge_expiry_custom_input",
        "fridge_expiry_custom_start",
        "fridge_expiry_item_card",
        "fridge_expiry_menu",
        "fridge_expiry_quick_set",
        "get_quick_recipes",
        "get_recipe",
        "handle_cart_photo_batch_from_chat",
        "handle_cart_photo_from_chat",
        "kitchen_home",
        "load_recipes",
        "mealplan_callbacks",
        "partner_eat_shared_cb",
        "quick_pick_recipes",
        "recipe_import_photo",
        "recipe_import_save",
        "recipe_import_start",
        "send_fridge",
        "send_shoplist",
        "shopping_list_keyboard",
        "show_recipes",
        "tail_delete_pantry_cb",
        "user_recipe_delete_ask_cb",
        "user_recipe_delete_do_cb",
        "user_recipe_edit_field_start_cb",
        "user_recipe_edit_input_msg",
        "user_recipe_edit_menu_cb",
        "view_recipe",
        "utc_now",
    ],
    "services.inbox_parser": [
        "InboxParseResult",
        "LLMClient",
        "ParsedInboxItem",
        "_SHORTCUT_TTL_SEC",
        "_apply_guardrails",
        "_extract_duration_minutes",
        "_extract_relative_delta",
        "_latest_assistant_query_type",
        "_split_clauses",
        "analyze_inbox_text",
        "compute_one_time_last_sent",
        "default_llm_client",
        "is_disrupted_routine_signal",
        "is_explicit_recipe_capture",
        "is_meal_profile_change_signal",
        "is_sick_signal",
        "normalize_text_with_vocab",
        "parse_inbox_fallback",
        "parse_inbox_offline",
        "resolve_temporal_expression",
        "validate_and_normalize_llm_items",
    ],
    "services.kitchen_ai": [
        "DIET_TAGS",
        "ENERGY_MODES",
        "LLMClient",
        "MEAL_SLOT_LABELS",
        "RECIPES_FILE",
        "_attach_plan_nutrition",
        "_expiring_pantry_id_set",
        "_is_sweet_breakfast",
        "_merge_missing_items",
        "_normalize_ai_recipe",
        "_parse_recipe_text_offline",
        "_pick_pantry_protein_booster",
        "_validate_public_url",
        "adapt_recipe_to_pantry",
        "add_missing_ingredients_to_shopping",
        "build_meal_plan_shopping_export",
        "build_shopping_export",
        "bulk_add_pantry_items",
        "commit_cooked_recipe",
        "compute_meal_plan_missing_shopping",
        "compute_pantry_deduct_amount",
        "deduct_pantry_entry",
        "detect_recipe_prep_warning",
        "filter_meal_plan_rows_for_user",
        "find_pantry_matches_for_meal_text",
        "from_base",
        "generate_ai_recipes_from_pantry",
        "generate_meal_plan",
        "get_meal_plan_view",
        "get_quick_recipes",
        "get_recipe",
        "get_recipe_for_user",
        "get_recipe_index",
        "get_user_meal_profile",
        "guess_pantry_category",
        "import_cart_items",
        "infer_meal_slot",
        "ingredients_match",
        "is_staple_ingredient",
        "load_recipes",
        "load_recipes_for_user",
        "local_date_str",
        "match_recipe_to_pantry",
        "parse_cart_input",
        "parse_recipe_from_input",
        "parse_recipe_ingredients_text",
        "parse_requested_deduct_qty",
        "recipe_allowed_for_profile",
        "scale_qty",
        "suggest_almost_ready_recipes",
        "suggest_meals_now",
        "swap_meal_plan_slot",
        "to_base",
        "unit_kind",
        "default_llm_client",
    ],
    "services.fitness_nutrition": [
        "ACTIVITY_MULTIPLIERS",
        "COACH_MODES",
        "EQUIPMENT_CATALOG",
        "EQUIPMENT_SHORT_LABELS",
        "GOAL_LABELS",
        "_build_offline_workout",
        "_inspect_and_tile_scale_image",
        "_match_nutrition_key",
        "_normalize_nutrition_dict",
        "_parse_label_math_offline",
        "build_lazy_start_workout",
        "calculate_daily_targets",
        "complete_workout",
        "estimate_recipe_nutrition",
        "evaluate_meal_check",
        "format_body_trend_feedback",
        "format_equipment_labels",
        "format_scale_saved_summary",
        "generate_personal_workout",
        "get_coach_directive",
        "get_daily_nutrition_advice",
        "infer_meal_slot",
        "is_habitual_meal_reply",
        "is_lazy_accept_reply",
        "is_meal_cancel_reply",
        "is_tall_scale_like_image",
        "looks_like_meal_clarification",
        "parse_label_macros_text",
        "parse_manual_food_label",
        "parse_meal_input",
        "parse_smart_scale_input",
        "score_recipe_for_macros",
        "default_llm_client",
    ],
    "mcp_server.tools": [
        "ToolError",
        "call_mcp_tool",
        "list_enabled_resources",
        "list_enabled_tools",
        "read_mcp_resource",
        "_tool_get_fitness_nutrition",
        "repo",
    ],
    "services.day_agent_service": [
        "KIND_ICONS",
        "KIND_LABELS",
        "PACE_LABELS",
        "SCHEDULE_STYLE_LABELS",
        "STATUS_ICONS",
        "_allocate_window",
        "_free_windows",
        "_from_min",
        "_now_local_min",
        "_round_up_5",
        "_to_min",
        "_to_rel_min",
        "add_quick_block_from_text",
        "build_day_schedule",
        "build_evening_review",
        "complete_agent_block",
        "get_current_and_next_block",
        "get_or_build_playbook",
        "hhmm_to_minutes",
        "invalidate_planned_day_blocks",
        "parse_agent_adjustment",
        "shift_agent_block",
        "shift_blocks_from",
        "skip_or_replace_block_by_query",
        "suggest_cultural_events",
        "sync_removed_day_plan_item",
        "utc_now",
    ],
    "scheduler.reminder": [
        "ReminderScheduler",
        "utc_now",
        "datetime",
        "repo",
    ],
    "services.pulse_service": [
        "SLOT_TITLES",
        "_confirmed_sleep_active",
        "_gather_slot_context",
        "_load_meta",
        "_normalize_hhmm",
        "_process_due_pulse_checkin",
        "build_pulse_message",
        "build_wake_checklist_keyboard",
        "check_night_violation",
        "close_open_food_pulse_slot",
        "complete_checkin",
        "compute_daily_slots",
        "confirm_bedtime",
        "get_effective_schedule",
        "is_day_off",
        "is_user_in_pulse_silence",
        "local_date_str",
        "process_pulse_tick",
        "record_hygiene_tick",
        "schedule_adhoc_snooze",
        "send_test_pulse_ping",
        "set_pulse_slot_enabled",
        "skip_checkin",
        "snooze_checkin",
    ],
    "services.calendar_service": [
        "build_gcal_oauth_start_url",
        "complete_gcal_oauth_callback",
        "create_unified_event",
        "delete_unified_event",
        "find_free_slots",
        "get_unified_events_for_date",
        "get_unified_events_range",
        "get_upcoming_or_active_busy_event",
        "has_past_event_on_date",
        "parse_ics_events",
        "process_calendar_alerts_tick",
        "process_calendar_sync_tick",
        "reschedule_unified_event",
        "search_events",
        "sync_user_calendars",
        "validate_ics_url",
        "get_gcal_settings",
        "_default_oauth_exchange",
        "_default_gcal_get",
        "_default_gcal_post",
        "_default_gcal_delete",
    ],
    "db.database": [
        "connect",
        "independent_connection",
        "init_db",
        "ensure_columns",
        "seed_routines",
        "seed_knowledge",
    ],
}

REMINDER_SCHEDULER_METHODS = [
    "__init__",
    "_deliver_desk_outbox_group",
    "_legacy_pings_active",
    "_maybe_shift_sleep",
    "_process_custom_reminders",
    "_reset_points_month",
    "_resolve_db_file_path",
    "_run_job_guarded",
    "_safe_send_message",
    "_send_custom",
    "_send_routine",
    "_tick",
    "_tick_affirmations",
    "_tick_bills",
    "_tick_bot_heartbeat",
    "_tick_calendar_alerts",
    "_tick_calendar_sync",
    "_tick_care",
    "_tick_custom",
    "_tick_daily_brief",
    "_tick_day_agent",
    "_tick_day_plan",
    "_tick_day_plan_evening",
    "_tick_desk_outbox",
    "_tick_focus",
    "_tick_household_snoozes",
    "_tick_inbox_recovery",
    "_tick_life_vault_alerts",
    "_tick_meds",
    "_tick_nutrition_evening",
    "_tick_pending_meals",
    "_tick_pulse",
    "_tick_regular_tasks_hygiene",
    "_tick_sleep_mode",
    "_tick_weekly_finance",
    "_tick_weekly_review",
    "_tick_weight_prompt",
    "_tick_wellness",
    "_weekly_home_plan",
    "start",
    "stop",
    "write_bot_heartbeat",
]


def _module_name_from_path(rel_path: str) -> str:
    return rel_path[:-3].replace("/", ".")


class Sprint33MonolithDecompositionTests(unittest.TestCase):
    def test_1_facade_and_submodule_sizes(self) -> None:
        for rel in FACADE_FILES:
            p = ROOT / rel
            self.assertTrue(p.is_file(), f"Missing facade: {rel}")
            line_count = len(p.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(
                line_count,
                400,
                f"Facade {rel} exceeds 400 lines ({line_count})",
            )

        for rel in NEW_SUBMODULE_FILES:
            p = ROOT / rel
            self.assertTrue(p.is_file(), f"Missing new submodule: {rel}")
            line_count = len(p.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(
                line_count,
                1250,
                f"Submodule {rel} exceeds 1250 lines ({line_count})",
            )

        for rel in SPRINT32_SIBLING_FILES:
            p = ROOT / rel
            self.assertTrue(p.is_file(), f"Missing Sprint 32 sibling: {rel}")

    def test_2_symbol_reexport_parity_and_scheduler_methods(self) -> None:
        # 2a. Explicit SPEC.md Section 2 symbols
        for mod_name, symbols in SPEC_SECTION2_SYMBOLS.items():
            mod = importlib.import_module(mod_name)
            for sym in symbols:
                self.assertTrue(
                    hasattr(mod, sym),
                    f"Facade {mod_name} missing SPEC symbol {sym}",
                )

        # 2b. AST + patch() scan across tests/ and production files
        facades = set(SPEC_SECTION2_SYMBOLS.keys())
        refs: dict[str, set[str]] = {k: set() for k in facades}
        patch_rx = re.compile(r"""patch(?:\.object)?\(\s*["']([A-Za-z0-9_.]+)["']""")

        for p in ROOT.rglob("*.py"):
            if ".venv" in p.parts or "__pycache__" in p.parts:
                continue
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(p))
            aliases: dict[str, str] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for n in node.names:
                        if n.name in facades:
                            aliases[n.asname or n.name] = n.name
                elif isinstance(node, ast.ImportFrom):
                    mod_path = node.module or ""
                    if mod_path in facades:
                        for n in node.names:
                            if n.name != "*":
                                refs[mod_path].add(n.name)
                    elif mod_path:
                        for n in node.names:
                            full = f"{mod_path}.{n.name}"
                            if full in facades:
                                aliases[n.asname or n.name] = full
                elif isinstance(node, ast.Attribute):
                    if isinstance(node.value, ast.Name) and node.value.id in aliases:
                        refs[aliases[node.value.id]].add(node.attr)
                    elif isinstance(node.value, ast.Attribute):
                        parts = []
                        cur = node.value
                        while isinstance(cur, ast.Attribute):
                            parts.append(cur.attr)
                            cur = cur.value
                        if isinstance(cur, ast.Name):
                            parts.append(cur.id)
                            full = ".".join(reversed(parts))
                            if full in facades:
                                refs[full].add(node.attr)
            for m in patch_rx.finditer(src):
                target = m.group(1)
                for mod_name in facades:
                    prefix = mod_name + "."
                    if target.startswith(prefix):
                        refs[mod_name].add(target[len(prefix) :].split(".")[0])

        for mod_name in sorted(facades):
            mod = importlib.import_module(mod_name)
            missing = sorted(s for s in refs[mod_name] if not hasattr(mod, s))
            self.assertEqual(missing, [], f"Missing AST/patch refs on {mod_name}: {missing}")

        # 2c. ReminderScheduler 42 methods & no independent_connection on scheduler.reminder
        self.assertEqual(len(REMINDER_SCHEDULER_METHODS), 42)
        for method_name in REMINDER_SCHEDULER_METHODS:
            self.assertTrue(
                hasattr(ReminderScheduler, method_name),
                f"ReminderScheduler missing method {method_name}",
            )
        self.assertFalse(hasattr(reminder_mod, "independent_connection"))

    def test_3_router_bindings_identity_aliases_and_shared_containers(self) -> None:
        self.assertEqual(len(kitchen_handler.router.message.handlers), 16)
        self.assertEqual(len(kitchen_handler.router.callback_query.handlers), 64)
        self.assertEqual(
            len(kitchen_handler.router.message.handlers)
            + len(kitchen_handler.router.callback_query.handlers),
            80,
        )

        self.assertIs(kitchen_handler.load_recipes, kitchen_ai.load_recipes)
        self.assertIs(kitchen_handler.get_recipe, kitchen_ai.get_recipe)
        self.assertIs(
            kitchen_handler._recipe_allowed_for_profile,
            kitchen_ai.recipe_allowed_for_profile,
        )
        self.assertIs(kitchen_handler.get_quick_recipes, kitchen_ai.get_quick_recipes)

        self.assertIs(inbox_service._DIALOG_HISTORY, inbox_dialog._DIALOG_HISTORY)
        self.assertIs(kitchen_handler._ADAPTED_RECIPES, kitchen_common._ADAPTED_RECIPES)
        self.assertIs(
            kitchen_handler._SHARED_COOKED_MEALS,
            kitchen_common._SHARED_COOKED_MEALS,
        )
        self.assertIs(kitchen_handler._COOK_LOG_BASE, kitchen_common._COOK_LOG_BASE)
        self.assertIs(
            kitchen_handler._CART_ALBUM_BUFFERS,
            kitchen_common._CART_ALBUM_BUFFERS,
        )
        self.assertIs(kitchen_ai._RECIPES_CACHE, kitchen_recipes._RECIPES_CACHE)

    def test_4_aiogram_free_import_isolation(self) -> None:
        groups = {
            "pulse": [
                "services.pulse_service",
                "services.pulse_copy",
                "services.pulse_slots",
                "services.pulse_cards",
                "services.pulse_checkins",
                "services.pulse_engine",
            ],
            "calendar": [
                "services.calendar_service",
                "services.calendar_ics",
                "services.calendar_gcal",
                "services.calendar_events",
                "services.calendar_alerts",
            ],
            "mcp_server": [
                "mcp_server.app",
                "mcp_server.tools",
                "mcp_server.tools_common",
                "mcp_server.tools_read",
                "mcp_server.tools_write",
                "mcp_server.tools_life",
                "mcp_server.tools_registry",
            ],
        }
        snippet = (
            "import importlib, json, sys; "
            "mods = json.loads(sys.argv[1]); "
            "\nfor m in mods:\n"
            "  importlib.import_module(m)\n"
            "  if 'aiogram' in sys.modules:\n"
            "    print(f'LEAK:{m}', file=sys.stderr); sys.exit(1)\n"
        )
        for group_name, isolated_modules in groups.items():
            with self.subTest(group=group_name):
                res = subprocess.run(
                    [sys.executable, "-c", snippet, json.dumps(isolated_modules)],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"aiogram isolation failed for group {group_name}: {res.stderr}",
                )

    def test_5_zero_circular_imports_in_fresh_subprocesses(self) -> None:
        all_modules = [
            _module_name_from_path(rel)
            for rel in (FACADE_FILES + NEW_SUBMODULE_FILES + SPRINT32_SIBLING_FILES)
        ]
        grouped: dict[str, list[str]] = {}
        for mod_name in all_modules:
            if mod_name.startswith("services.inbox_"):
                key = "services_inbox"
            elif mod_name.startswith("services.kitchen_"):
                key = "services_kitchen"
            elif mod_name.startswith("services.pulse_") or mod_name.startswith("services.calendar_"):
                key = "services_pulse_calendar"
            elif mod_name.startswith("services."):
                key = "services_other"
            elif mod_name.startswith("handlers."):
                key = "handlers"
            elif mod_name.startswith("mcp_server."):
                key = "mcp_server"
            elif mod_name.startswith("scheduler."):
                key = "scheduler"
            else:
                key = "other"
            grouped.setdefault(key, []).append(mod_name)

        snippet = (
            "import importlib, json, sys; "
            "mods = json.loads(sys.argv[1]); "
            "\nfor m in mods:\n"
            "  try:\n"
            "    importlib.import_module(m)\n"
            "  except Exception as exc:\n"
            "    print(f'FAIL:{m}:{exc!r}', file=sys.stderr); raise\n"
        )
        for group_name, mods in sorted(grouped.items()):
            with self.subTest(group=group_name):
                res = subprocess.run(
                    [sys.executable, "-c", snippet, json.dumps(mods)],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"Grouped isolated import failed for {group_name}:\n{res.stderr}",
                )

    def test_6_zero_utcnow_in_prod_and_repositories_parity(self) -> None:
        prod_dirs = {
            "db",
            "services",
            "handlers",
            "scheduler",
            "utils",
            "mcp_server",
            "hidl",
            "middlewares",
        }
        bad_utcnow = [
            str(p.relative_to(ROOT))
            for p in ROOT.rglob("*.py")
            if ".venv" not in p.parts
            and "__pycache__" not in p.parts
            and (
                p.parts[len(ROOT.parts)] in prod_dirs
                or p.name in ("main.py", "llm_client.py", "config.py")
            )
            and ".utcnow()" in p.read_text(encoding="utf-8")
        ]
        self.assertEqual(bad_utcnow, [], f"Found .utcnow() in prod: {bad_utcnow}")

        # Verify db/repositories.py parity with db/repos/*.py
        repo_modules = [
            calendar_repo,
            repo_common,
            day_agent_repo,
            day_plan_repo,
            household_repo,
            inbox_repo,
            karma_pulse_repo,
            life_vault_repo,
            mcp_auth_repo,
            nutrition_repo,
            pantry_repo,
            planning_repo,
            recipes_repo,
            routines_repo,
            users_repo,
            wardrobe_repo,
            weights_repo,
            wellness_repo,
        ]
        for submod in repo_modules:
            for name, obj in submod.__dict__.items():
                if name.startswith("__"):
                    continue
                if getattr(obj, "__module__", None) == submod.__name__:
                    self.assertTrue(
                        hasattr(repo, name),
                        f"db/repositories.py missing {name} from {submod.__name__}",
                    )
                    self.assertIs(
                        getattr(repo, name),
                        obj,
                        f"db/repositories.py identity mismatch for {name}",
                    )

        missing_repo_refs = []
        for folder in ("db", "services", "handlers", "scheduler", "utils", "mcp_server", "hidl", "tests"):
            for p in (ROOT / folder).rglob("*.py"):
                txt = p.read_text(encoding="utf-8")
                for m in re.finditer(r"\brepo\.([A-Za-z_][A-Za-z0-9_]*)", txt):
                    if not hasattr(repo, m.group(1)):
                        missing_repo_refs.append((str(p.relative_to(ROOT)), m.group(1)))
        self.assertEqual(missing_repo_refs, [])

    def test_7a_patch_forwarding_recipes_file(self) -> None:
        orig_file = kitchen_ai.RECIPES_FILE
        self.addCleanup(setattr, kitchen_ai, "RECIPES_FILE", orig_file)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = pathlib.Path(tmpdir) / "custom_recipes.json"
            payload = [
                {
                    "id": "s33_patch_r1",
                    "title": "Патч-салат",
                    "time_minutes": 5,
                    "base_servings": 1,
                    "tags": ["vegan", "fast"],
                    "ingredients": [{"name": "Огурец", "qty": 100, "unit": "г"}],
                    "steps": ["Нарезать."],
                }
            ]
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            kitchen_ai.RECIPES_FILE = tmp_path

            loaded = kitchen_ai.load_recipes()
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["id"], "s33_patch_r1")
            rec = kitchen_ai.get_recipe("s33_patch_r1")
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(rec["title"], "Патч-салат")


class Sprint33AsyncPatchForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.user = dict(await ensure_user(self.db, 773301, "Sprint33 Tester"))
        self.uid = int(self.user["id"])

    async def test_7b_patch_forwarding_kitchen_render_shoplist(self) -> None:
        cb = SimpleNamespace(
            data="kitchen:shoplist:personal:2",
            from_user=SimpleNamespace(id=self.user["telegram_id"], full_name="Sprint33 Tester"),
            message=MagicMock(),
            answer=AsyncMock(),
        )
        with patch("handlers.kitchen._render_shoplist", new=AsyncMock()) as mock_render:
            await kitchen_shop.show_shoplist(cb, self.db)
            mock_render.assert_awaited_once_with(cb, self.db, scope="personal", page=2)
            cb.answer.assert_awaited_once()

    async def test_7c_patch_forwarding_fitness_parse_meal_input(self) -> None:
        fake_dish = {
            "ok": True,
            "title": "Тестовый тост",
            "kcal": 210,
            "protein_g": 12.0,
            "fat_g": 8.0,
            "carbs_g": 22.0,
        }
        now = datetime.datetime(2026, 12, 30, 12, 0, 0)
        with patch(
            "services.fitness_nutrition.parse_meal_input",
            new=AsyncMock(return_value=fake_dish),
        ) as mock_parse:
            res = await fitness_nutrition.evaluate_meal_check(
                self.db,
                self.user,
                "тост с яйцом",
                now_utc=now,
            )
        mock_parse.assert_awaited_once()
        self.assertTrue(res["ok"])
        self.assertEqual(res["dish"]["title"], "Тестовый тост")

    async def test_7d_patch_forwarding_independent_connection_in_desk_outbox(self) -> None:
        now = datetime.datetime(2026, 12, 30, 12, 0, 0)
        await self.db.execute(
            """
            INSERT INTO desk_outbox (
                user_id, event_id, event_type, priority, text,
                deliver_after_utc, status, created_at
            )
            VALUES (?, 'ev_1', 'submission', 'normal', 'Проверка', '2026-12-30T11:00:00Z', 'pending', '2026-12-30T10:00:00Z')
            """,
            (self.uid,),
        )
        await self.db.commit()

        bot = MagicMock()
        bot.send_message = AsyncMock()
        sched = ReminderScheduler(bot, self.db)

        entered: list[aiosqlite.Connection] = []

        @asynccontextmanager
        async def _fake_independent_connection(conn):
            entered.append(conn)
            yield conn

        with patch("db.database.independent_connection", side_effect=_fake_independent_connection):
            delivered = await sched._tick_desk_outbox(now_utc=now)

        self.assertEqual(len(entered), 1)
        self.assertIs(entered[0], self.db)
        self.assertEqual(delivered, 0)
        row = await (
            await self.db.execute("SELECT status FROM desk_outbox WHERE event_id='ev_1'")
        ).fetchone()
        self.assertEqual(row["status"], "suppressed_unlinked")
