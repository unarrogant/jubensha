import { onBeforeUnmount, onMounted } from "vue";

export function useStageSpeech(roomId) {
  const stageSpeechPrompts = {
    waiting: "The room is waiting for players. Please wait until the cast is complete.",
    role_selection: "Role assignment has begun. Check your character information and wait for the host to start.",
    intro: "The introduction phase has begun. Introduce your public identity, keep your secrets private, and ask the host questions when needed.",
    investigation: "The investigation phase has begun. Search locations, inspect objects, or submit a deduction to the host.",
    discussion: "The discussion phase has begun. Share evidence, challenge theories, and organize your deductions.",
    voting: "The final voting phase has begun. Please cast your vote.",
    ending: "The final review has begun. Listen as the host reconstructs the case and reveals every character's fate.",
  };
  const spokenStageKeys = new Set();
  let pendingStageSpeech = null;

  function hasSpokenStage(stageKey) {
    if (spokenStageKeys.has(stageKey)) return true;
    try {
      return window.sessionStorage.getItem(`stage-voice:${stageKey}`) === "1";
    } catch {
      return false;
    }
  }

  function rememberSpokenStage(stageKey) {
    spokenStageKeys.add(stageKey);
    try {
      window.sessionStorage.setItem(`stage-voice:${stageKey}`, "1");
    } catch {
      // 语音记录不是游戏状态，存储不可用时不影响游戏流程。
    }
  }

  function playPendingStageSpeech() {
    const pending = pendingStageSpeech;
    if (!pending || typeof window === "undefined" || !("speechSynthesis" in window)) return;

    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(pending.prompt);
    utterance.lang = "en-US";
    utterance.rate = 0.95;
    utterance.pitch = 1;
    utterance.onstart = () => {
      rememberSpokenStage(pending.stageKey);
      if (pendingStageSpeech?.stageKey === pending.stageKey) {
        pendingStageSpeech = null;
      }
    };
    utterance.onerror = () => {
      // 浏览器未获得用户手势时保留待播报内容，下一次点击页面会重试。
      pendingStageSpeech = pending;
    };
    window.speechSynthesis.speak(utterance);
  }

  function speakStagePrompt(state) {
    const stageId = state?.stage_id;
    const prompt = stageSpeechPrompts[stageId];
    if (!prompt || typeof window === "undefined" || !("speechSynthesis" in window)) return;

    const stageKey = `${roomId.value}:${stageId}:${state?.stage_started_at || ""}`;
    if (hasSpokenStage(stageKey)) return;
    if (pendingStageSpeech?.stageKey === stageKey) return;

    pendingStageSpeech = { stageKey, prompt };
    playPendingStageSpeech();
  }

  function retryPendingStageSpeech() {
    if (pendingStageSpeech) playPendingStageSpeech();
  }

  onMounted(() => window.addEventListener("pointerdown", retryPendingStageSpeech, { passive: true }));
  onBeforeUnmount(() => {
    window.removeEventListener("pointerdown", retryPendingStageSpeech);
    pendingStageSpeech = null;
    window.speechSynthesis?.cancel();
  });
  return speakStagePrompt;
}
