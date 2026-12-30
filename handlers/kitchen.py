from __future__ import annotations

import asyncio
import datetime
import io
import json
import logging
import math
import os
import re
import secrets
import time
from html import escape as _html_escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from keyboards.common import food_menu_keyboard, main_menu_keyboard
from services import fitness_nutrition, household_service, kitchen_ai
from utils.pantry import format_quantity, is_low
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.texts import error
from utils.time import format_date_display, format_time_local, local_date_str, utc_now
from utils.user import ensure_user

from handlers.kitchen_common import (
    CartImportState,
    CookingState,
    DIET_TAGS,
    FridgeExpiryState,
    PantryAddState,
    PantryBulkState,
    PantryEditState,
    RECIPE_CATEGORIES,
    RECIPES_FILE,
    RecipeEditState,
    RecipeImportState,
    ShoppingAddState,
    _ADAPTED_MAX_ITEMS,
    _ADAPTED_RECIPES,
    _ADAPTED_TTL_SEC,
    _AMT_HEAD_RE,
    _CART_ALBUM_BUFFERS,
    _CART_ALBUM_DEBOUNCE_SEC,
    _COOK_LOG_BASE,
    _COOK_LOG_BASE_MAX,
    _COOK_LOG_BASE_TTL_SEC,
    _DIGITS_RE,
    _EXPIRES_DM_RE,
    _PARENS_BLOCK_RE,
    _SHARED_COOKED_MAX,
    _SHARED_COOKED_MEALS,
    _SHARED_COOKED_TTL_SEC,
    _STEP_PREFIX_RE,
    _UNIT_G_RE,
    _UNIT_KG_RE,
    _UNIT_L_RE,
    _UNIT_ML_RE,
    _WS_RE,
    _build_portion_edit_row,
    _build_tail_cleanup_rows,
    _cancel_fsm_keyboard,
    _diet_label,
    _format_ing_line,
    _from_base,
    _get_adapted_recipe,
    _get_cook_log_base,
    _get_meal_profile,
    _get_shared_cooked_meal,
    _h,
    _is_cancel_text,
    _parse_amount_unit,
    _parse_expires,
    _prune_adapted_recipes,
    _prune_ttl_map,
    _recipe_button_text,
    _recipe_in_category,
    _safe_answer_callback,
    _safe_int,
    _scale_qty,
    _scope_switch_row,
    _short_pantry_label,
    _store_adapted_recipe,
    _store_cook_log_base,
    _store_shared_cooked_meal,
    _to_base,
    _unit_kind,
    kitchen_main_keyboard,
    recipes_categories_keyboard,
    recipes_list_keyboard,
    recipes_paged_keyboard,
    shopping_list_keyboard,
)
from handlers.kitchen_shop import (
    _render_shoplist,
    add_minimum_shoplist,
    add_shop_amount,
    add_shop_name,
    add_shop_start,
    build_kitchen_home_payload,
    del_shop_item,
    export_shoplist,
    finish_shopping,
    kitchen_cancel_fsm,
    kitchen_cmd,
    kitchen_home,
    send_shoplist,
    show_shoplist,
    toggle_shop_item,
)
from handlers.kitchen_recipes import (
    _RECIPE_EDIT_PROMPTS,
    _build_recipe_card_keyboard,
    _format_recipe_card_text,
    _format_suggestion_line,
    _get_owned_user_recipe,
    _render_recipe_card_payload,
    _render_user_recipe_edit_menu,
    _suggestion_action_row,
    adapt_apply_cb,
    adapt_recipe_cb,
    almost_ready_recipes,
    kitchen_more_food,
    quick_pick_recipes,
    show_recipes,
    show_recipes_category,
    user_recipe_delete_ask_cb,
    user_recipe_delete_do_cb,
    user_recipe_edit_cancel_cb,
    user_recipe_edit_field_start_cb,
    user_recipe_edit_input_msg,
    user_recipe_edit_menu_cb,
    view_recipe,
)
from handlers.kitchen_cooking import (
    _handle_cook_and_log_result,
    _handle_cook_fast_result,
    _notify_partners_after_cook,
    add_recipe_missing_to_shop,
    cook_and_log_adapted_commit,
    cook_and_log_commit,
    cook_auto_add_shop,
    cook_check_ingredients,
    cook_commit,
    cook_edit_logged_portion_cb,
    cook_fast_adapted_commit,
    cook_fast_commit,
    partner_eat_shared_cb,
    tail_delete_pantry_cb,
)
from handlers.kitchen_mealplan import (
    _WEEKDAY_SHORT,
    _format_plan_day_header,
    _handle_mealplan_drop,
    _handle_mealplan_edit,
    _handle_mealplan_export,
    _handle_mealplan_shop,
    _handle_mealplan_swap,
    _render_meal_plan_payload,
    mealplan_callbacks,
    mealplan_cmd,
)
from handlers.kitchen_fridge import (
    _build_expired_triage_payload,
    _build_fridge_audit_payload,
    _build_fridge_payload,
    _find_user_pantry_item,
    _finish_bulk_pantry_message,
    _render_fridge_expiry_list,
    fridge_add_amount_handler,
    fridge_add_name_handler,
    fridge_add_start,
    fridge_audit_all_ok_cb,
    fridge_audit_cb,
    fridge_audit_empty_cb,
    fridge_audit_ok_cb,
    fridge_bulk_handler,
    fridge_bulk_start,
    fridge_clean_expired,
    fridge_delete_item,
    fridge_delete_menu,
    fridge_expired_clear_ask_cb,
    fridge_expired_clear_do_cb,
    fridge_expired_extend_cb,
    fridge_expired_remove_one_cb,
    fridge_expired_triage_cb,
    fridge_expiring_view,
    fridge_expiry_custom_input,
    fridge_expiry_custom_start,
    fridge_expiry_item_card,
    fridge_expiry_menu,
    fridge_expiry_quick_set,
    fridge_save,
    fridge_view,
    send_fridge,
)
from handlers.kitchen_import_chef import (
    _RECIPE_IMPORT_PROMPT,
    _download_photo_bytes,
    _merge_cart_previews,
    _parse_cart_messages_batch,
    _render_ai_recipes_list,
    _show_cart_preview,
    _show_recipe_import_preview,
    addrecipe_cmd,
    ai_chef_back,
    ai_chef_cook_and_log,
    ai_chef_save_recipe,
    ai_chef_suggest,
    ai_chef_view_recipe,
    cart_import_confirm,
    cart_import_photo,
    cart_import_start,
    cart_import_text,
    handle_cart_photo_batch_from_chat,
    handle_cart_photo_from_chat,
    recipe_import_photo,
    recipe_import_save,
    recipe_import_start,
    recipe_import_text,
)

router = Router()
logger = logging.getLogger(__name__)

# Exact object-identity aliases preserved for compatibility / tests
load_recipes = kitchen_ai.load_recipes
get_recipe = kitchen_ai.get_recipe
_recipe_allowed_for_profile = kitchen_ai.recipe_allowed_for_profile
get_quick_recipes = kitchen_ai.get_quick_recipes

# --- ROUTER REGISTRATION (EXACT ORIGINAL ORDER: 80 bindings across 79 handlers) ---
router.message.register(kitchen_cmd, Command("kitchen"))
router.callback_query.register(kitchen_home, lambda c: c.data == "kitchen:main")

router.callback_query.register(show_shoplist, lambda c: c.data and c.data.startswith("kitchen:shoplist"))
router.message.register(send_shoplist, Command("shoplist"))
router.callback_query.register(toggle_shop_item, lambda c: c.data and c.data.startswith("kitchen:shop_toggle:"))
router.callback_query.register(del_shop_item, lambda c: c.data and c.data.startswith("kitchen:shop_del:"))
router.callback_query.register(finish_shopping, lambda c: c.data and c.data.startswith("kitchen:shop_finish"))
router.callback_query.register(export_shoplist, lambda c: c.data and c.data.startswith("kitchen:shop_export:"))
router.callback_query.register(kitchen_cancel_fsm, lambda c: c.data == "kitchen:cancel_fsm")
router.callback_query.register(add_shop_start, lambda c: c.data and c.data.startswith("kitchen:shop_add"))
router.message.register(add_shop_name, ShoppingAddState.name, lambda m: bool(m.text and not m.text.startswith("/")))
router.message.register(add_shop_amount, ShoppingAddState.amount, lambda m: bool(m.text and not m.text.startswith("/")))

router.callback_query.register(
    quick_pick_recipes,
    lambda c: c.data and (c.data == "kitchen:quick_pick" or c.data.startswith("kitchen:quick_pick:")),
)
router.callback_query.register(
    almost_ready_recipes,
    lambda c: c.data and (c.data == "kitchen:almost_ready" or c.data.startswith("kitchen:almost_ready:")),
)
router.callback_query.register(kitchen_more_food, lambda c: c.data == "kitchen:more_food")
router.callback_query.register(show_recipes, lambda c: c.data == "kitchen:recipes")
router.callback_query.register(show_recipes_category, lambda c: c.data and c.data.startswith("kitchen:recipes_cat:"))
router.callback_query.register(view_recipe, lambda c: c.data and c.data.startswith("kitchen:cook_view:"))
router.callback_query.register(user_recipe_edit_menu_cb, lambda c: c.data and c.data.startswith("kitchen:ur_edit:"))
router.callback_query.register(user_recipe_edit_field_start_cb, lambda c: c.data and c.data.startswith("kitchen:ur_ef:"))
router.callback_query.register(user_recipe_edit_cancel_cb, lambda c: c.data and c.data.startswith("kitchen:ur_edit_cancel:"))
router.message.register(
    user_recipe_edit_input_msg,
    RecipeEditState.waiting_input,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.callback_query.register(user_recipe_delete_ask_cb, lambda c: c.data and c.data.startswith("kitchen:ur_del_ask:"))
router.callback_query.register(user_recipe_delete_do_cb, lambda c: c.data and c.data.startswith("kitchen:ur_del_do:"))
router.callback_query.register(adapt_recipe_cb, lambda c: c.data and c.data.startswith("kitchen:adapt:"))
router.callback_query.register(adapt_apply_cb, lambda c: c.data and c.data.startswith("kitchen:adapt_apply:"))

router.callback_query.register(cook_and_log_commit, lambda c: c.data and c.data.startswith("kitchen:cook_and_log:"))
router.callback_query.register(cook_and_log_adapted_commit, lambda c: c.data and c.data.startswith("kitchen:cook_and_log_ad:"))
router.callback_query.register(add_recipe_missing_to_shop, lambda c: c.data and c.data.startswith("kitchen:add_miss:"))
router.callback_query.register(
    cook_fast_commit,
    lambda c: c.data and (c.data.startswith("kitchen:cook_fast:") or c.data.startswith("kitchen:cook_deduct:")),
)
router.callback_query.register(
    cook_fast_adapted_commit,
    lambda c: c.data and (c.data.startswith("kitchen:cook_fast_ad:") or c.data.startswith("kitchen:cook_deduct_ad:")),
)
router.callback_query.register(cook_edit_logged_portion_cb, lambda c: c.data and c.data.startswith("kitchen:cook_edit_log:"))
router.callback_query.register(tail_delete_pantry_cb, lambda c: c.data and c.data.startswith("kitchen:tail_del:"))
router.callback_query.register(partner_eat_shared_cb, lambda c: c.data and c.data.startswith("kitchen:partner_eat:"))
router.callback_query.register(cook_check_ingredients, lambda c: c.data and c.data.startswith("kitchen:cook_check:"))
router.callback_query.register(cook_commit, lambda c: c.data == "kitchen:cook_done")

router.message.register(mealplan_cmd, Command("mealplan"))
router.callback_query.register(
    mealplan_callbacks,
    lambda c: c.data and (c.data == "kitchen:meal_plan" or c.data.startswith("kitchen:meal_plan:")),
)
router.callback_query.register(cook_auto_add_shop, lambda c: c.data == "kitchen:shop_auto_add")

router.callback_query.register(fridge_view, lambda c: c.data == "kitchen:fridge")
router.callback_query.register(fridge_expiring_view, lambda c: c.data in {"kitchen:fridge_expiring", "pantry:expiring"})
router.callback_query.register(fridge_clean_expired, lambda c: c.data == "pantry:clean_expired")
router.callback_query.register(
    fridge_expired_triage_cb,
    lambda c: c.data and c.data.startswith("kitchen:fridge_expired_triage"),
)
router.callback_query.register(fridge_audit_cb, lambda c: c.data and c.data.startswith("kitchen:fridge_audit"))
router.callback_query.register(fridge_audit_ok_cb, lambda c: c.data and c.data.startswith("kitchen:audit_ok:"))
router.callback_query.register(fridge_audit_empty_cb, lambda c: c.data and c.data.startswith("kitchen:audit_empty:"))
router.callback_query.register(fridge_audit_all_ok_cb, lambda c: c.data == "kitchen:audit_all_ok")
router.callback_query.register(
    fridge_expired_remove_one_cb,
    lambda c: c.data and (c.data.startswith("kitchen:exp_drop:") or c.data.startswith("kitchen:exp_used:")),
)
router.callback_query.register(fridge_expired_extend_cb, lambda c: c.data and c.data.startswith("kitchen:exp_ext:"))
router.callback_query.register(fridge_expired_clear_ask_cb, lambda c: c.data == "kitchen:exp_clear_ask")
router.callback_query.register(fridge_expired_clear_do_cb, lambda c: c.data == "kitchen:exp_clear_do")
router.callback_query.register(fridge_delete_menu, lambda c: c.data == "kitchen:fridge_del_view")
router.callback_query.register(fridge_delete_item, lambda c: c.data and c.data.startswith("kitchen:fridge_del:"))
router.callback_query.register(fridge_expiry_menu, lambda c: c.data == "kitchen:fridge_expiry_view")
router.callback_query.register(fridge_expiry_item_card, lambda c: c.data and c.data.startswith("kitchen:fridge_exp_item:"))
router.callback_query.register(fridge_expiry_quick_set, lambda c: c.data and c.data.startswith("kitchen:fridge_exp_set:"))
router.callback_query.register(fridge_expiry_custom_start, lambda c: c.data and c.data.startswith("kitchen:fridge_exp_custom:"))
router.message.register(fridge_expiry_custom_input, FridgeExpiryState.waiting_date)
router.callback_query.register(add_minimum_shoplist, lambda c: c.data == "kitchen:shop_min:add")
router.callback_query.register(fridge_bulk_start, lambda c: c.data == "kitchen:fridge_bulk")
router.message.register(
    fridge_bulk_handler,
    PantryBulkState.text,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.callback_query.register(fridge_add_start, lambda c: c.data == "kitchen:fridge_add")
router.message.register(
    fridge_add_name_handler,
    PantryAddState.name,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.message.register(
    fridge_add_amount_handler,
    PantryAddState.amount,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.callback_query.register(fridge_save, lambda c: c.data and c.data.startswith("kitchen:cat:"))

router.callback_query.register(cart_import_start, lambda c: c.data == "kitchen:cart_import")
router.message.register(cart_import_photo, CartImportState.confirm, F.photo)
router.message.register(cart_import_photo, CartImportState.waiting_input, F.photo)
router.message.register(
    cart_import_text,
    CartImportState.waiting_input,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.callback_query.register(cart_import_confirm, lambda c: c.data and c.data.startswith("kitchen:cart_confirm:"))

router.callback_query.register(ai_chef_suggest, lambda c: c.data == "kitchen:ai_chef")
router.callback_query.register(ai_chef_view_recipe, lambda c: c.data and c.data.startswith("kitchen:ai_view:"))
router.callback_query.register(ai_chef_cook_and_log, lambda c: c.data and c.data.startswith("kitchen:ai_cook:"))
router.callback_query.register(ai_chef_save_recipe, lambda c: c.data and c.data.startswith("kitchen:ai_save:"))
router.callback_query.register(ai_chef_back, lambda c: c.data == "kitchen:ai_back")

router.message.register(addrecipe_cmd, Command("addrecipe"))
router.callback_query.register(recipe_import_start, lambda c: c.data == "kitchen:recipe_import")
router.message.register(recipe_import_photo, RecipeImportState.waiting_input, F.photo)
router.message.register(
    recipe_import_text,
    RecipeImportState.waiting_input,
    lambda m: bool(m.text and not m.text.startswith("/")),
)
router.callback_query.register(recipe_import_save, lambda c: c.data == "kitchen:recipe_import_save")
