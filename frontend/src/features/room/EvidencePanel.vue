<script setup>
import { computed, ref, onMounted, onBeforeUnmount } from "vue";
import AnnotatedText from "../../components/AnnotatedText.vue";
import ExpressionAssistant from "./ExpressionAssistant.vue";
import { useClueStore } from "../../stores/clues";
import { useInvestigationStore } from "../../stores/investigation";

const props = defineProps({
  character: Object,
  readingProps: Object,
  canInvestigate: Boolean,
  session: Object,
  wsToast: Object,
});
const emit = defineEmits(["enter", "inspect"]);
const clueStore = useClueStore();
const investigationStore = useInvestigationStore();
const activeRailTab = ref("clues");
const expandedClueIds = ref([]);
const openedClue = ref(null);
const languageScaffold = computed(() => props.character?.language_scaffold || {});

function getClueAssetUrl(clue) {
  return clueStore.imageUrls[clue.id];
}

function hideBrokenClueImage(event) {
  event.currentTarget.hidden = true;
}

function toggleClueExpand(clueId) {
  expandedClueIds.value = expandedClueIds.value.includes(clueId)
    ? expandedClueIds.value.filter((id) => id !== clueId)
    : [...expandedClueIds.value, clueId];
}

function isClueClamped(clue) {
  return clueStore.clueBody(clue).length > 96 && !expandedClueIds.value.includes(clue.id);
}

function openClueViewer(clue) {
  openedClue.value = clue;
}

function closeClueViewer() {
  openedClue.value = null;
}

function handleEscape(event) {
  if (event.key === "Escape") closeClueViewer();
}

onMounted(() => window.addEventListener("keydown", handleEscape));
onBeforeUnmount(() => window.removeEventListener("keydown", handleEscape));
</script>

<template>
  <aside class="pane rail">
    <div class="ws-toast" :class="{ on: wsToast.on }">
      {{ wsToast.text }}<b v-if="wsToast.clueId"> {{ wsToast.clueId }}</b>
    </div>

    <div class="seg">
      <button
        type="button"
        :class="{ on: activeRailTab === 'clues' }"
        @click="activeRailTab = 'clues'"
      >线索墙<small>{{ clueStore.count }}</small></button>
      <button
        type="button"
        :class="{ on: activeRailTab === 'timeline' }"
        @click="activeRailTab = 'timeline'"
      >时间线</button>
      <button
        type="button"
        :class="{ on: activeRailTab === 'search' }"
        @click="activeRailTab = 'search'"
      >搜证</button>
      <button
        type="button"
        :class="{ on: activeRailTab === 'speak' }"
        @click="activeRailTab = 'speak'"
      >表达</button>
    </div>

    <div class="rail-body">
      <div v-show="activeRailTab === 'clues'" class="tabpane">
        <p class="hint">公开线索全员可见。搜证线索只发给首位发现者。推理线索可由每人独立解锁，每条推理每人只能成功一次。</p>
        <div v-if="!clueStore.wall.length" class="empty">
          <strong>线索墙目前是空的。</strong>
          <span>它会随你的搜证与推理逐步长出来。</span>
        </div>
        <div
          v-for="clue in clueStore.wall"
          :key="clue.id"
          class="clue"
          :class="{ new: clueStore.newIds.includes(clue.id) }"
        >
          <button class="thumb" type="button" @click="openClueViewer(clue)">
            <img
              v-if="getClueAssetUrl(clue)"
              :src="getClueAssetUrl(clue)"
              :alt="`${clueStore.clueTitle(clue)}线索卡`"
              @error="hideBrokenClueImage"
            />
          </button>
          <div class="cc">
            <div class="top">
              <b>{{ clueStore.clueTitle(clue) }}</b>
              <span class="vis" :class="clue.visibility === 'public' ? 'pub' : 'pri'">
                {{ clue.visibility === "public" ? "公开" : "私密 · 仅你" }}
              </span>
            </div>
            <small>{{ clue.title }} · {{ clue.id.replace("clue_", "#") }}</small>
            <p :class="{ clamp: isClueClamped(clue) }">{{ clueStore.clueBody(clue) }}</p>
            <button
              v-if="clueStore.clueBody(clue).length > 96"
              class="more"
              type="button"
              @click="toggleClueExpand(clue.id)"
            >{{ expandedClueIds.includes(clue.id) ? "收起" : "展开全文" }}</button>
          </div>
        </div>
      </div>

      <div v-show="activeRailTab === 'timeline'" class="tabpane">
        <p class="hint">时间线来自角色卡，只按你的角色下发。</p>
        <ul v-if="character?.timeline?.length" class="tl">
          <li v-for="item in character.timeline" :key="`${item.time}-${item.description}`">
            <time>{{ item.time }}</time>
            <div>
              <span v-if="item.phase" class="ph">{{ item.phase }}</span>
              <AnnotatedText :text="item.description" v-bind="readingProps" />
            </div>
          </li>
        </ul>
        <div v-else class="empty">
          <strong>这个角色还没有时间线。</strong>
          <span>可以向主持人询问角色当夜的行踪。</span>
        </div>
      </div>

      <div v-show="activeRailTab === 'search'" class="tabpane">
        <p class="hint">
          {{ canInvestigate
            ? "先点地点，再点物品，发送后才会搜查。每件物品你只能搜一次。"
            : "搜证只在搜证阶段开放；进入该阶段后这里会列出可以前往的地点。" }}
        </p>
        <div v-if="investigationStore.loading" class="empty">
          <strong>正在读取地点清单…</strong>
        </div>
        <div v-else-if="!investigationStore.locations.length" class="empty">
          <strong>{{ investigationStore.error || "暂时没有可以前往的地点。" }}</strong>
          <span>阶段切换后会自动重新载入。</span>
        </div>
        <div
          v-for="location in investigationStore.locations"
          :key="location.id"
          class="loc"
          :class="{
            on: investigationStore.isEntered(location.id),
            spent: investigationStore.isEntered(location.id)
              && investigationStore.objectsOf(location.id).length > 0
              && investigationStore.progressOf(location.id).done
                === investigationStore.objectsOf(location.id).length,
          }"
        >
          <div class="lh">
            <b>{{ location.name_zh }}</b>
            <span
              v-if="investigationStore.isEntered(location.id) && investigationStore.objectsOf(location.id).length"
              class="prog"
            >{{ investigationStore.progressOf(location.id).done }}/{{ investigationStore.objectsOf(location.id).length }}</span>
            <span
              v-else
              class="tag"
              :class="investigationStore.isEntered(location.id) ? 'done' : 'open'"
            >{{ investigationStore.isEntered(location.id) ? "已进入" : "可进入" }}</span>
          </div>
          <p>{{ location.summary_zh }}</p>

          <div v-if="investigationStore.isEntered(location.id)">
            <div v-if="investigationStore.objectsOf(location.id).length" class="objs">
              <div
                v-for="object in investigationStore.objectsOf(location.id)"
                :key="object.id"
                class="objrow"
                :class="investigationStore.statusOf(object.id)"
              >
                <button
                  v-if="investigationStore.statusOf(object.id) === 'free'"
                  class="obj"
                  type="button"
                  :disabled="!canInvestigate"
                  @click="emit('inspect', location, object)"
                >
                  <span class="st"></span>
                  <span class="nm">{{ object.name_zh }}</span>
                  <span class="mk">填入输入框</span>
                </button>
                <div v-else class="obj">
                  <span class="st"></span>
                  <span class="nm">{{ object.name_zh }}</span>
                  <span class="mk">已搜查</span>
                </div>
                <p v-if="investigationStore.statusOf(object.id) === 'mine'" class="res">
                  {{ investigationStore.myResults[object.id] }}
                </p>
              </div>
            </div>
          </div>
          <button
            v-else
            class="loc-act"
            type="button"
            :disabled="!canInvestigate"
            @click="emit('enter', location)"
          >进入{{ location.name_zh }}</button>
        </div>
      </div>

      <div v-show="activeRailTab === 'speak'" class="tabpane">
        <ExpressionAssistant
          :room-id="session?.roomId"
          :player-id="session?.playerId"
          :scaffold="languageScaffold"
        />
      </div>
    </div>
  </aside>
  <div class="viewer" :class="{ on: openedClue }" @click.self="closeClueViewer">
    <div v-if="openedClue" class="sheet">
      <img
        v-if="getClueAssetUrl(openedClue)"
        :src="getClueAssetUrl(openedClue)"
        :alt="`${clueStore.clueTitle(openedClue)}线索卡原图`"
        @error="hideBrokenClueImage"
      />
      <div class="txt">
        <span>{{ openedClue.visibility === "public" ? "Public clue · 全员同步" : "Private clue · 仅你可见" }}</span>
        <h3>{{ clueStore.clueTitle(openedClue) }}</h3>
        <p class="cn">{{ openedClue.title }}</p>
        <p class="body">{{ clueStore.clueBody(openedClue) }}</p>
        <p v-if="openedClue.tags?.length" class="src">标签：{{ openedClue.tags.join("、") }}</p>
      </div>
    </div>
    <button class="x" type="button" @click="closeClueViewer">✕</button>
  </div>
</template>

<style scoped>
.obj:disabled, .loc-act:disabled { opacity: 0.45; cursor: not-allowed; }
.res { margin: 0; }
</style>
