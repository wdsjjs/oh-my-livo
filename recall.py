"""Build and resolve the turn-local selection catalog described by MindMem."""

from dataclasses import asdict

from memory_schema import SLOTS
from model import ModelError
from store import Episode, StateEntry


# Appendix A specifies the two storage forms but does not map individual
# dimensions to one form. These dimensions usually contain a narrative.
TEXT_SLOTS = frozenset({
    "user.reality.context",
    "user.psychology.pattern",
    "user.self.view",
    "avatar.identity",
    "role.identity",
    "role.background",
    "role.values_principles",
    "role.inner_landscape",
    "role.expression_style",
    "role.affection_style",
    "relationship.position",
    "relationship.stage",
    "relationship.state",
    "relationship.emotional_residue",
    "storyworld.state",
})
MAX_PER_SLOT = 8
DEFAULT_MAX_SELECTED = 16


def build_available_slots(states: list[StateEntry], candidates: list[Episode]) -> list[dict]:
    """Expose all canonical dimensions followed by the vector candidate slot."""
    grouped: dict[str, list[StateEntry]] = {slot: [] for slot in SLOTS}
    for entry in states:
        if entry.slot not in grouped:
            raise ModelError("可选记忆包含未知槽位")
        grouped[entry.slot].append(entry)

    catalog = []
    for slot, label in SLOTS.items():
        # Multiple independently sourced entries remain independently selectable.
        entries = []
        for index, entry in enumerate(grouped[slot]):
            content = asdict(entry)
            del content["slot"]
            content["state_id"] = content.pop("id")
            entries.append({"index": index, **content})
        catalog.append({
            "id": len(catalog) + 1,
            "slot": slot,
            "label": label,
            "type": "text" if slot in TEXT_SLOTS and len(entries) <= 1 else "structured",
            "entries": entries,
        })

    entries = [
        {
            "index": index,
            "episode_id": episode.id,
            "user_text": episode.user_text,
            "reply": episode.reply,
            "created_at": episode.created_at,
        }
        for index, episode in enumerate(candidates)
    ]
    catalog.append({
        "id": len(catalog) + 1,
        "slot": "episodic.vector_candidates",
        "label": "历史对话检索候选",
        "type": "structured",
        "entries": entries,
    })
    return catalog


class RecallCatalog:
    """Resolve validated local slot/item coordinates to persistent record IDs."""

    def __init__(self, states: list[StateEntry], candidates: list[Episode]):
        self.slots = build_available_slots(states, candidates)
        self._slots_by_id = {slot["id"]: slot for slot in self.slots}

    def resolve(
        self, decision: dict, max_selected: int = DEFAULT_MAX_SELECTED
    ) -> tuple[list[int], list[int], str]:
        if type(max_selected) is not int or max_selected < 0:
            raise ValueError("max_selected must be a nonnegative integer")
        if not isinstance(decision, dict) or set(decision) != {"thinking", "selected_slots"}:
            raise ModelError("记忆选择需要 thinking 和 selected_slots 字段")
        thinking = decision["thinking"]
        selections = decision["selected_slots"]
        if not isinstance(thinking, str) or len(thinking) > 400:
            raise ModelError("记忆选择结果的回复方向无效")
        if not isinstance(selections, list):
            raise ModelError("selected_slots 必须为列表")

        seen_slots: set[int] = set()
        state_ids: list[int] = []
        episode_ids: list[int] = []
        for selection in selections:
            if not isinstance(selection, dict) or set(selection) not in ({"id"}, {"id", "c"}):
                raise ModelError("每项记忆选择只能包含 id 和可选的 c 字段")
            slot_id = selection["id"]
            if type(slot_id) is not int or slot_id not in self._slots_by_id:
                raise ModelError("记忆选择引用了未知槽位 ID")
            if slot_id in seen_slots:
                raise ModelError("同一槽位只能选择一次")
            seen_slots.add(slot_id)

            slot = self._slots_by_id[slot_id]
            entries = slot["entries"]
            if "c" in selection:
                indices = selection["c"]
                if slot["type"] != "structured":
                    raise ModelError("文本槽位不支持 c 字段")
                if not isinstance(indices, list) or not indices:
                    raise ModelError("c 必须包含至少一个有效条目索引")
                if any(type(i) is not int or not 0 <= i < len(entries) for i in indices):
                    raise ModelError("记忆选择引用了未知条目索引")
                if len(set(indices)) != len(indices):
                    raise ModelError("同一条目不能重复选择")
            else:
                indices = list(range(len(entries)))
                if not indices:
                    raise ModelError("无法选择空记忆槽位")

            if len(indices) > MAX_PER_SLOT:
                raise ModelError("每个槽位最多选择 8 个条目")
            for index in indices:
                entry = entries[index]
                if "state_id" in entry:
                    entry_id = entry["state_id"]
                    if entry_id in state_ids:
                        raise ModelError("同一记忆条目不能重复选择")
                    state_ids.append(entry_id)
                else:
                    entry_id = entry["episode_id"]
                    if entry_id in episode_ids:
                        raise ModelError("同一历史对话不能重复选择")
                    episode_ids.append(entry_id)
            if len(state_ids) + len(episode_ids) > max_selected:
                raise ModelError(f"记忆选择超过 {max_selected} 个内容条目的预算")

        return state_ids, episode_ids, thinking.strip()
