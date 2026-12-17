import { playerToken } from "./session";

const API_BASE_URL =
  // Use the dev-server/Nginx proxy by default so browser requests stay same-origin.
  // Set VITE_API_BASE_URL only when the API is hosted on a separate origin.
  import.meta.env.VITE_API_BASE_URL || "/api";

export const CONTENT_BASE_URL =
  import.meta.env.VITE_CONTENT_BASE_URL || "/content";

async function request(path, options = {}) {
  const headers = {
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(data?.detail || `请求失败（${response.status}）`);
  }
  return data;
}

function adminHeaders(token) {
  return token
    ? { Authorization: `Bearer ${token}` }
    : {};
}

export function adminLogin(username, password) {
  return request("/admin/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
}

export function getAdminRooms(token, { status = "all", limit = 50 } = {}) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (status && status !== "all") query.set("status", status);
  return request(`/admin/rooms?${query}`, {
    headers: adminHeaders(token),
  });
}

export function getAdminOverview(token) {
  return request("/admin/overview", {
    headers: adminHeaders(token),
  });
}

export function getAdminRoom(roomId, token) {
  return request(`/admin/rooms/${encodeURIComponent(roomId)}`, {
    headers: adminHeaders(token),
  });
}

export const getScripts = () => request("/scripts");
export const getWaitingRooms = () => request("/rooms");

export function createRoom({ scriptId, hostName }) {
  return request("/rooms", {
    method: "POST",
    body: JSON.stringify({ script_id: scriptId, host_name: hostName }),
  });
}

export function joinRoom(roomId, name) {
  return request(`/rooms/${encodeURIComponent(roomId)}/join`, {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export const getRoom = (roomId) =>
  request(`/rooms/${encodeURIComponent(roomId)}`);
export const getRoomPlayers = (roomId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/players`);

export function startRoom(roomId, hostPlayerId) {
  return request(`/rooms/${encodeURIComponent(roomId)}/start`, {
    headers: playerHeaders(roomId, hostPlayerId),
    method: "POST",
    body: JSON.stringify({ host_player_id: hostPlayerId }),
  });
}

export function exitRoom(roomId, playerId) {
  return request(`/rooms/${encodeURIComponent(roomId)}/exit`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({ player_id: playerId }),
  });
}

function playerHeaders(roomId, playerId) {
  return { "X-Player-Token": playerToken(roomId, playerId) };
}

export const getMyCharacter = (roomId, playerId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/players/${encodeURIComponent(playerId)}/character`,
    { headers: playerHeaders(roomId, playerId) });
export const getGameState = (roomId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/state`);
export function getRoomSync(roomId, playerId, since = "") {
  const path = `/rooms/${encodeURIComponent(roomId)}/players/${encodeURIComponent(playerId)}/sync`;
  return request(`${path}?${new URLSearchParams({ since })}`, {
    headers: playerHeaders(roomId, playerId), cache: "no-store", signal: AbortSignal.timeout(10000),
  });
}

export function getEnglishExpression(roomId, playerId, { mode, text, level }) {
  return request(`/rooms/${encodeURIComponent(roomId)}/players/${encodeURIComponent(playerId)}/expression`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({ mode, text, level }),
    signal: AbortSignal.timeout(25000),
  });
}
const cluePath = (roomId, playerId) =>
  `/rooms/${encodeURIComponent(roomId)}/players/${encodeURIComponent(playerId)}/clues`;

export const getMyClues = (roomId, playerId) =>
  request(cluePath(roomId, playerId), { headers: playerHeaders(roomId, playerId) });

export async function getClueImage(roomId, playerId, clueId) {
  const path = `${cluePath(roomId, playerId)}/${encodeURIComponent(clueId)}/image`;
  const response = await fetch(`${API_BASE_URL}${path}`, { headers: playerHeaders(roomId, playerId) });
  return response.ok ? response.blob() : null;
}

export const getInvestigationLocations = (roomId, playerId) =>
  request(
    `/rooms/${encodeURIComponent(roomId)}/investigation/locations?${new URLSearchParams({ player_id: playerId })}`,
    { headers: playerHeaders(roomId, playerId) },
  );

export function enterInvestigationLocation(roomId, playerId, locationId) {
  return request(`/rooms/${encodeURIComponent(roomId)}/investigation/enter`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({ player_id: playerId, location_id: locationId }),
  });
}

export function inspectInvestigationObject(roomId, playerId, locationId, objectText) {
  return request(`/rooms/${encodeURIComponent(roomId)}/investigation/inspect`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({
      player_id: playerId,
      location_id: locationId,
      object_text: objectText,
    }),
  });
}
export const getMessages = (roomId, playerId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/messages?${new URLSearchParams({ player_id: playerId })}`,
    { headers: playerHeaders(roomId, playerId) });

export const getVoteStatus = (roomId, playerId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/vote?${new URLSearchParams({ player_id: playerId })}`,
    { headers: playerHeaders(roomId, playerId) });

export function submitStagePoll(session, game, action) {
  return request(`/rooms/${encodeURIComponent(session.roomId)}/stage-poll`, {
    method: "POST",
    body: JSON.stringify({
      player_id: session.playerId,
      token: session.stageVoteToken,
      stage_started_at: game.stage_started_at,
      poll_id: game.stage_poll?.id ?? null,
      action,
    }),
  });
}

export function castVote(roomId, playerId, suspectId) {
  return request(`/rooms/${encodeURIComponent(roomId)}/vote`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({
      player_id: playerId,
      suspect_id: suspectId,
    }),
  });
}

export function getAdminAgentAudit(roomId, token) {
  return request(`/admin/rooms/${encodeURIComponent(roomId)}/agent-audit`, {
    headers: adminHeaders(token),
  });
}

export function getAdminRoomSummary(roomId, token) {
  return request(`/admin/rooms/${encodeURIComponent(roomId)}/summary`, {
    headers: adminHeaders(token),
  });
}

export function getAdminPlayerHistory(roomId, playerId, token) {
  return request(
    `/admin/rooms/${encodeURIComponent(roomId)}/players/${encodeURIComponent(playerId)}/history`,
    { headers: adminHeaders(token) },
  );
}

export function exportAdminRoom(roomId, token) {
  return fetch(`${API_BASE_URL}/admin/rooms/${encodeURIComponent(roomId)}/export`, {
    headers: adminHeaders(token),
  }).then(async (response) => {
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      throw new Error(data?.detail || `导出失败（${response.status}）`);
    }
    return response.blob();
  });
}

export function deleteAdminRoom(roomId, token) {
  return request(`/admin/rooms/${encodeURIComponent(roomId)}`, {
    method: "DELETE",
    headers: adminHeaders(token),
  });
}

export const getPeerReviewStatus = (roomId, playerId) =>
  request(`/rooms/${encodeURIComponent(roomId)}/peer-review?${new URLSearchParams({ player_id: playerId })}`,
    { headers: playerHeaders(roomId, playerId) });

export function submitPeerReview(roomId, playerId, bestSpeakerId, bestReasonerId) {
  return request(`/rooms/${encodeURIComponent(roomId)}/peer-review`, {
    headers: playerHeaders(roomId, playerId),
    method: "POST",
    body: JSON.stringify({
      player_id: playerId,
      best_speaker_id: bestSpeakerId,
      best_reasoner_id: bestReasonerId,
    }),
  });
}
