<script setup>
import { computed } from "vue";
import AnnotatedText from "../../components/AnnotatedText.vue";
import ParagraphTranslation from "../../components/ParagraphTranslation.vue";
import { useRoomStore } from "../../stores/room";

const props = defineProps({
  character: Object, players: Array, session: Object, script: Object,
  readingProps: Object, getPlayerVoiceStatus: Function,
});
const roomStore = useRoomStore();
const characterAvatarUrl = computed(() => roomStore.getAssetUrl(props.script, props.character?.avatar));

function getPlayerAvatarUrl(player) {
  return roomStore.getAssetUrl(props.script, player?.character_avatar);
}

// 没有角色图片的剧本也要保留角色视觉标识。
// 优先取角色名称首字，只有角色名称尚未公开时才回退到玩家昵称。
function getPlayerAvatarInitial(player) {
  const label = String(player?.character_name || player?.name || "?").trim();
  return Array.from(label)[0] || "?";
}

function getRelationshipName(relationship) {
  if (relationship?.name || relationship?.character_name) {
    return relationship.name || relationship.character_name;
  }

  const knownNames = {
    macbeth: "Macbeth",
    lady_macbeth: "Lady Macbeth",
    banquo: "Banquo",
    malcolm: "Malcolm",
    macduff: "Macduff",
  };
  return knownNames[relationship?.target_id] || "未知角色";
}
</script>

<template>
  <aside class="pane char">
    <div class="char-hero">
      <div class="ava">
        <img v-if="characterAvatarUrl" :src="characterAvatarUrl" :alt="character?.public_name || character?.name" />
        <template v-else>{{ (character?.public_name || character?.name)?.slice(0, 1) || "?" }}</template>
      </div>
      <h3>{{ character?.public_name || character?.name || "尚未分配角色" }}</h3>
      <p>玩家 {{ session?.playerName || "匿名" }} · 你的角色</p>
    </div>

    <div class="blk">
      <h4>Public Identity · 公开身份</h4>
      <p>
        <AnnotatedText
          :text="character?.public_profile || '暂无公开身份。'"
          v-bind="readingProps"
        />
      </p>

    </div>

    <div v-if="character?.case_background" class="blk">
      <h4>Case · 案件信息</h4>
      <p><AnnotatedText :text="character.case_background" v-bind="readingProps" /></p>
    </div>

    <div class="blk priv">
      <h4>Private · 仅你可见</h4>
      <p v-if="character?.public_name">真实姓名 {{ character.name }}</p>
      <p v-if="character?.tagline">{{ character.tagline }}<ParagraphTranslation :translation="character.translations?.[character.tagline]" /></p>
      <ul>
        <li v-for="secret in character?.secrets || []" :key="secret">
          <AnnotatedText :text="secret" v-bind="readingProps" />
        </li>
        <li v-for="information in character?.initial_information || []" :key="information">
          <AnnotatedText :text="information" v-bind="readingProps" />
        </li>
      </ul>
      <p v-if="character?.private_background">
        <AnnotatedText :text="character.private_background" v-bind="readingProps" />
      </p>
      <p
        v-if="!character?.secrets?.length && !character?.initial_information?.length && !character?.private_background"
      >角色卡没有额外私密内容。</p>
    </div>

    <div v-if="character?.goals?.length" class="blk">
      <h4>Goals · 目标</h4>
      <ul>
        <li v-for="goal in character.goals" :key="goal">
          <AnnotatedText :text="goal" v-bind="readingProps" />
        </li>
      </ul>
    </div>

    <div v-if="character?.relationships?.length" class="blk">
      <h4>Relationships · 关系</h4>
      <ul>
        <li
          v-for="relationship in character.relationships"
          :key="relationship.character_id || relationship.name"
        >
          <strong style="color: var(--paper)">{{ getRelationshipName(relationship) }}</strong>
          <span v-if="relationship.description"> — </span>
          <AnnotatedText
            v-if="relationship.description"
            :text="relationship.description"
            v-bind="readingProps"
          />
        </li>
      </ul>
    </div>

    <div v-if="character?.story?.length" class="blk">
      <h4>Story · 你的经历</h4>
      <ul>
        <li v-for="paragraph in character.story" :key="paragraph">
          <AnnotatedText :text="paragraph" v-bind="readingProps" />
        </li>
      </ul>
    </div>

    <div v-if="character?.core_rules?.length" class="blk">
      <h4>Rules · 本局规则</h4>
      <ul>
        <li v-for="rule in character.core_rules" :key="rule">
          {{ rule }}<ParagraphTranslation :translation="character.translations?.[rule]" />
        </li>
      </ul>
    </div>

    <div class="blk" style="padding: 0">
      <h4 style="padding: 13px 15px 0">Cast · 在场玩家</h4>
      <div
        v-for="(player, index) in players"
        :key="player.id || `${player.name}-${index}`"
        class="cast"
      >
        <span class="ava">
          <img
            v-if="getPlayerAvatarUrl(player)"
            :src="getPlayerAvatarUrl(player)"
            :alt="player.character_name || player.name"
          />
          <template v-else>{{ getPlayerAvatarInitial(player) }}</template>
        </span>
        {{ player.name }} · {{ player.character_name || "角色未公开" }}
        <small class="say" :class="getPlayerVoiceStatus(player).tone">
          {{ getPlayerVoiceStatus(player).label }}
        </small>
      </div>
    </div>
  </aside>
</template>
