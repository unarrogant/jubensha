const stages = ["waiting", "role_selection", "intro", "investigation", "discussion", "voting", "ending"];

export function acceptsGame(current, next) {
  if (!next?.stage_id) return false;
  if (!current) return true;
  if (stages.indexOf(next.stage_id) < stages.indexOf(current.stage_id)) return false;
  if (current.room_status === "ended" && next.room_status !== "ended") return false;
  if (current.vote_open && next.stage_id === "voting" && !next.vote_open) return false;
  return (next.revision ?? 0) >= (current.revision ?? 0);
}

export function clockText(deadline, now) {
  const end = Date.parse(deadline);
  if (!Number.isFinite(end)) return "--:--";
  const seconds = Math.max(0, Math.ceil((end - now) / 1000));
  return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, "0")).join(":");
}

export function mergeMessages(history, incoming) {
  const byId = new Map(history.map(message => [message.id, message]));
  for (const message of incoming) if (message?.id) byId.set(message.id, message);
  return [...byId.values()].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
}
