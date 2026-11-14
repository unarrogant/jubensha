import re
from typing import Any

from app.interfaces.ports import RoomRepositoryPort, ScriptBundlePort


class ReasoningService:
    def __init__(
        self,
        room_repository: RoomRepositoryPort,
        bundle_loader: ScriptBundlePort,
    ):
        self.room_repository = room_repository
        self.bundle_loader = bundle_loader

    @staticmethod
    def _normalize(text: str) -> str:
        """Normalize player text before deterministic rule validation."""
        return re.sub(r"\s+", "", (text or "").casefold())

    @classmethod
    def _match_required_fact_groups(
        cls,
        reasoning: str,
        rule: dict[str, Any],
    ) -> tuple[list[str], list[list[str]]]:
        """Match the model's candidate against facts configured by the script.

        Each inner list is an OR group and every group is required.  For
        example ``[["guards", "侍卫"], ["drugged", "下药"]]`` means that
        the player's reasoning must mention one guard term and one drug term.
        The model may propose a rule, but only this deterministic check can
        authorize its side effect.
        """
        groups = rule.get("required_fact_groups")
        if not isinstance(groups, list) or not groups:
            # Older bundles did not carry structured facts. Keep them working
            # until migrated, while all current bundled scripts use groups.
            return ["legacy_rule_without_fact_groups"], []

        normalized = cls._normalize(reasoning)
        matched: list[str] = []
        missing: list[list[str]] = []
        for group in groups:
            alternatives = [
                str(term).strip()
                for term in (group if isinstance(group, list) else [group])
                if str(term).strip()
            ]
            hit = next(
                (term for term in alternatives if cls._normalize(term) in normalized),
                None,
            )
            if hit:
                matched.append(hit)
            elif alternatives:
                missing.append(alternatives)
        return matched, missing

    @staticmethod
    def _rule_clues_exist(bundle: dict[str, Any], clue_ids: list[str]) -> bool:
        if "clues" not in bundle:
            # Compatibility with old in-memory fixtures; production bundles
            # always contain a clues list and are checked strictly.
            return True
        clues = bundle.get("clues", [])
        if not isinstance(clues, list):
            return False
        available = {
            str(clue.get("id"))
            for clue in clues
            if isinstance(clue, dict) and clue.get("id")
        }
        return all(clue_id in available for clue_id in clue_ids)

    def unlock_rule(
        self,
        room_id: str,
        player_id: str,
        rule_id: str,
        reasoning: str,
    ) -> dict:
        room = self.room_repository.get(room_id)

        if room is None:
            raise FileNotFoundError("room not found")
        if room["status"] != "playing":
            raise ValueError("game has not started")

        player = next(
            (item for item in room.get("players", [])
             if item.get("id") == player_id),
            None,
        )
        if player is None:
            raise ValueError("player is not in this room")

        bundle = self.bundle_loader.load(
            room["script_id"],
            room["script_version"],
        )
        stage_id = room.get("game", {}).get("stage_id")
        rule = next(
            (item for item in bundle.get("unlock_rules", [])
             if item.get("id") == rule_id),
            None,
        )
        if rule is None:
            return {
                "channel": "PRIVATE_MESSAGE",
                "status": "not_found",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
                "data": {
                    "reason_code": "RULE_NOT_FOUND",
                    "guidance": ["请围绕当前剧本中的人物、时间线和已获得线索重新组织推理。"],
                },
            }
        if stage_id not in rule.get("allowed_stages", []):
            raise ValueError("rule is not allowed in the current stage")

        clue_ids = [str(item) for item in rule.get("unlock_clues", []) if item]
        if not self._rule_clues_exist(bundle, clue_ids):
            # A broken script must never create a phantom clue in room state.
            return {
                "channel": "PRIVATE_MESSAGE",
                "status": "error",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
                "data": {"reason_code": "CLUE_NOT_FOUND_IN_SCRIPT"},
            }

        reasoning_state = room.setdefault(
            "reasoning",
            {"triggered_rule_ids": []},
        )
        if rule.get("once", False) and rule_id in reasoning_state["triggered_rule_ids"]:
            return {
                "channel": "PRIVATE_MESSAGE",
                "status": "already_triggered",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
            }

        matched_terms, missing_groups = self._match_required_fact_groups(
            reasoning,
            rule,
        )
        if missing_groups:
            return {
                "channel": "PRIVATE_MESSAGE",
                "status": "incomplete",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
                "data": {
                    "reason_code": "REASONING_TOO_VAGUE",
                    "matched_terms": matched_terms,
                    "missing_fact_groups": missing_groups,
                    "guidance": [
                        "请把人物、关键行为和造成的结果联系起来。",
                        "不要只说谁可疑，说明你认为发生了什么以及依据是什么。",
                    ],
                },
            }

        reasoning_state = room.setdefault(
            "reasoning",
            {"triggered_rule_ids": []},
        )
        if (
            rule.get("once", False)
            and rule_id in reasoning_state["triggered_rule_ids"]
        ):
            return {
                "channel": "PRIVATE_MESSAGE",
                # 这是给 Agent 的内部状态，不直接展示给玩家。
                "status": "already_triggered",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
            }

        def trigger(fresh_room: dict) -> bool:
            fresh_state = fresh_room.setdefault(
                "reasoning",
                {"triggered_rule_ids": []},
            )
            # 同一条推理被重复提交或并发提交时，只有提交成功的那一次发线索。
            if (
                rule.get("once", False)
                and rule_id in fresh_state["triggered_rule_ids"]
            ):
                return False

            fresh_player = next(
                (item for item in fresh_room.get("players", [])
                 if item.get("id") == player_id),
                None,
            )
            if fresh_player is None:
                raise ValueError("player is not in this room")

            player_clue_ids = fresh_player.setdefault("clue_ids", [])
            for clue_id in clue_ids:
                if clue_id not in player_clue_ids:
                    player_clue_ids.append(clue_id)

            fresh_state["triggered_rule_ids"].append(rule_id)
            return True

        updated = self.room_repository.mutate(room_id, trigger)
        if updated is None:
            raise FileNotFoundError("room not found")
        if not updated[1]:
            return {
                "channel": "PRIVATE_MESSAGE",
                "status": "already_triggered",
                "message": None,
                "rule_id": rule_id,
                "clue_ids": [],
                "delivery": "triggering_player",
            }

        return {
            "channel": "PRIVATE_MESSAGE",
            "status": "success",
            "message": rule.get(
                "private_message",
                "Your reasoning revealed a private clue.",
            ),
            "rule_id": rule_id,
            "clue_ids": clue_ids,
            "delivery": "triggering_player",
            "data": {
                "matched_terms": matched_terms,
            },
        }
