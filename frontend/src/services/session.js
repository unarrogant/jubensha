export const SESSION_KEY = "script_game_tab_session";

export function readSession(roomId = null) {
  try {
    const session = JSON.parse(sessionStorage.getItem(SESSION_KEY) || "null");
    return roomId && session?.roomId !== roomId ? null : session;
  } catch { return null; }
}

export function playerToken(roomId, playerId) {
  const session = readSession(roomId);
  return session?.playerId === playerId ? session?.stageVoteToken || "" : "";
}
