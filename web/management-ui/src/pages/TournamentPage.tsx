import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Checkbox,
  Col,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Form,
  Image,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Popconfirm,
  Row,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  PlusOutlined,
  ReloadOutlined,
  SaveOutlined,
  SyncOutlined,
  TrophyOutlined,
} from "@ant-design/icons";
import { apiRequest, type DataSourceMeta, safeImageUrl, splitList } from "../api/client";
import { isPlaceholderGroupName, useDirectory } from "../api/directory";
import { onManagementEvent } from "../api/events";
import {
  type CatalogGameOption,
  type CatalogSongItem,
  RuleSchemaEditor,
} from "../components/RuleSchemaEditor";
import {
  type RuleValidationIssue,
  validateScorePayload,
} from "../utils/ruleValidation";
import { SnapshotStatusTag } from "../components/SnapshotStatusTag";
import {
  EVENT_STATUS_META,
  PARTICIPANT_STATUS_META,
  ROLE_PRESET_LABELS,
  RULE_TEMPLATES,
  SCORE_LOG_ACTION_META,
  TOURNAMENT_PERM_META,
  VISIBILITY_OPTIONS,
} from "../utils/tournamentI18n";

const { Text } = Typography;

const TEMPLATE_8_PICK_3 = RULE_TEMPLATES[0].spec;

const ALL_PERMS = [
  "manage_event",
  "manage_participants",
  "submit_score",
  "override_score",
  "sync_score",
];

export const TournamentPage: React.FC = () => {
  const { message } = AntdApp.useApp();
  const directory = useDirectory();
  const tourApi = useCallback(
    <T = any,>(
      path: string,
      body?: unknown,
      options?: { forceRefresh?: boolean; onMeta?: (meta: DataSourceMeta) => void },
    ) => apiRequest<T>(`tournament/${path}`, body, options),
    [],
  );

  const [listData, setListData] = useState<any>(null);
  const [snapshotMeta, setSnapshotMeta] = useState<DataSourceMeta | null>(null);
  const [currentId, setCurrentId] = useState<number | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [activeTab, setActiveTab] = useState("overview");
  const [loading, setLoading] = useState(false);

  // Rule schema & arcade-helper catalog
  const [rulesSchema, setRulesSchema] = useState<any>(null);
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [schemaError, setSchemaError] = useState("");
  const [catalogGames, setCatalogGames] = useState<CatalogGameOption[]>([]);
  const [catalogGamesLoaded, setCatalogGamesLoaded] = useState(false);

  // Create Drawer
  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm();
  const [createRuleSpec, setCreateRuleSpec] = useState<any>(() =>
    JSON.parse(JSON.stringify(TEMPLATE_8_PICK_3)),
  );
  const [createRuleJsonError, setCreateRuleJsonError] = useState("");
  const [createRuleErrors, setCreateRuleErrors] = useState<RuleValidationIssue[]>([]);
  const [createEditorKey, setCreateEditorKey] = useState(0);
  const [creating, setCreating] = useState(false);

  // Overview
  const [metaForm] = Form.useForm();
  const [savingMeta, setSavingMeta] = useState(false);
  const [recalcStage, setRecalcStage] = useState("");
  const [recalcBusy, setRecalcBusy] = useState(false);

  // Rules & Sandbox
  const [ruleDraft, setRuleDraft] = useState<any>({});
  const [ruleJsonError, setRuleJsonError] = useState("");
  const [ruleErrors, setRuleErrors] = useState<RuleValidationIssue[]>([]);
  const [savingRule, setSavingRule] = useState(false);
  const [sbStage, setSbStage] = useState("");
  const [sbTrack, setSbTrack] = useState("");
  const [sbGame, setSbGame] = useState("");
  const [sbTask, setSbTask] = useState("");
  const [sbPayload, setSbPayload] = useState("{}");
  const [sbResult, setSbResult] = useState<any>(null);

  // Members
  const [membersData, setMembersData] = useState<any>(null);
  const [memberForm] = Form.useForm();

  // Participants
  const [partStage, setPartStage] = useState("");
  const [partPage, setPartPage] = useState(1);
  const [partData, setPartData] = useState<any>(null);
  const [teamForm] = Form.useForm();
  const [partForm] = Form.useForm();
  const [bindForm] = Form.useForm();
  const [entryForm] = Form.useForm();

  // Scoring & Audit
  const [scoreStage, setScoreStage] = useState("");
  const [scoreParticipants, setScoreParticipants] = useState<any[]>([]);
  const [scoreParticipantId, setScoreParticipantId] = useState<number | undefined>();
  const [scoreGame, setScoreGame] = useState("");
  const [scoreTask, setScoreTask] = useState("");
  const [scorePayload, setScorePayload] = useState<Record<string, any>>({});
  const [scoreValidationShown, setScoreValidationShown] = useState(false);
  const [overrideReason, setOverrideReason] = useState("");
  const [overrideLock, setOverrideLock] = useState(true);
  const [scorePreview, setScorePreview] = useState<any>(null);
  const [scoresData, setScoresData] = useState<any>(null);
  const [scorePage, setScorePage] = useState(1);
  const [logsData, setLogsData] = useState<any>(null);
  const [logPage, setLogPage] = useState(1);
  const [voidModal, setVoidModal] = useState<any>(null);
  const [voidReason, setVoidReason] = useState("");
  const [participantGameScores, setParticipantGameScores] = useState<any[]>([]);

  // Rankings & Sync
  const [rankingId, setRankingId] = useState("");
  const [rankingData, setRankingData] = useState<any>(null);
  const [syncStage, setSyncStage] = useState("");
  const [syncGames, setSyncGames] = useState("");
  const [syncSummary, setSyncSummary] = useState<any>(null);

  const ensureSchema = useCallback(async () => {
    if (!catalogGamesLoaded) {
      setCatalogGamesLoaded(true);
      tourApi<{ games?: CatalogGameOption[] }>("catalog-games")
        .then((res) => setCatalogGames(res.games || []))
        .catch(() => setCatalogGames([]));
    }
    if (rulesSchema || schemaLoading) return;
    setSchemaLoading(true);
    setSchemaError("");
    try {
      const s = await tourApi("rules-schema");
      setRulesSchema(s);
    } catch (err: any) {
      setSchemaError(err.message || "无法加载规则 Schema");
    } finally {
      setSchemaLoading(false);
    }
  }, [rulesSchema, schemaLoading, catalogGamesLoaded, tourApi]);

  const handleSearchCatalog = useCallback(
    async (query: string, gameCode?: string) => {
      const params = new URLSearchParams({ q: query });
      if (gameCode) params.set("game", gameCode);
      return tourApi<{ items: CatalogSongItem[]; total: number }>(
        `catalog-search?${params.toString()}`,
      );
    },
    [tourApi],
  );

  const loadList = useCallback(
    async (preferredId?: number | null, forceRefresh = false, silent = false) => {
      if (!silent) setLoading(true);
      try {
        const res = await tourApi<any>("list", undefined, {
          forceRefresh,
          onMeta: setSnapshotMeta,
        });
        setListData(res);
        const items: any[] = res.items || [];
        const chosen =
          preferredId !== undefined
            ? preferredId
            : currentId !== null && items.some((i) => i.id === currentId)
              ? currentId
              : items[0]?.id ?? null;
        setCurrentId(chosen);
        if (chosen === null) setDetail(null);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [tourApi, currentId, message],
  );

  const detailReqRef = useRef(0);

  const reconcileRuleSelectors = useCallback(
    (ruleSpec: any, resetAll = false) => {
      const nextStages: any[] = ruleSpec?.stages || [];
      const nextTracks: any[] = ruleSpec?.tracks || [];
      const nextGames: any[] = ruleSpec?.games || [];
      const nextBoards: any[] = ruleSpec?.leaderboards || [];
      const firstStage = nextStages[0]?.stage_id || "";
      const firstTrack = nextTracks[0]?.track_id || "";
      const firstGame = nextGames[0]?.game_id || "";
      const firstBoard = nextBoards[0]?.leaderboard_id || "";

      const pick = (prev: string, list: any[], key: string, fallback: string) =>
        !resetAll && prev && list.some((item) => item[key] === prev) ? prev : fallback;

      setRecalcStage((prev) => pick(prev, nextStages, "stage_id", firstStage));
      setSbStage((prev) => pick(prev, nextStages, "stage_id", firstStage));
      setSbTrack((prev) => pick(prev, nextTracks, "track_id", firstTrack));
      setSbGame((prev) => pick(prev, nextGames, "game_id", firstGame));
      setPartStage((prev) => pick(prev, nextStages, "stage_id", firstStage));
      setScoreStage((prev) => pick(prev, nextStages, "stage_id", firstStage));
      setScoreGame((prev) => pick(prev, nextGames, "game_id", firstGame));
      setSyncStage((prev) => pick(prev, nextStages, "stage_id", firstStage));
      setRankingId((prev) => pick(prev, nextBoards, "leaderboard_id", firstBoard));
      if (resetAll) {
        setPartPage(1);
        setScorePage(1);
        setLogPage(1);
        partForm.setFieldsValue({ track_id: firstTrack || undefined });
      }
    },
    [partForm],
  );

  const loadDetail = useCallback(
    async (id: number, forceRefresh = false) => {
      const reqId = ++detailReqRef.current;
      setLoading(true);
      try {
        const d = await tourApi<any>(
          `detail?${new URLSearchParams({ id: String(id) })}`,
          undefined,
          { forceRefresh, onMeta: setSnapshotMeta },
        );
        if (reqId !== detailReqRef.current) return;
        setDetail(d);
        setRuleDraft(JSON.parse(JSON.stringify(d.rule_spec || {})));
        setRuleJsonError("");
        metaForm.setFieldsValue({
          name: d.name,
          description: d.description || "",
          status: d.status,
          visibility_mode: d.visibility_mode,
          allowed_group_ids: Array.isArray(d.allowed_group_ids)
            ? d.allowed_group_ids.map(String)
            : [],
          timezone: d.timezone,
        });
        setMembersData(null);
        setPartData(null);
        setScoreParticipants([]);
        setScoreParticipantId(undefined);
        setScorePayload({});
        setScoresData(null);
        setLogsData(null);
        setRankingData(null);
        partForm.resetFields();
        bindForm.resetFields();
        entryForm.resetFields();
        reconcileRuleSelectors(d.rule_spec, true);
        setSbResult(null);
        setScorePreview(null);
        setParticipantGameScores([]);
        setSyncSummary(null);
      } catch (err: any) {
        if (reqId === detailReqRef.current) message.error(err.message);
      } finally {
        if (reqId === detailReqRef.current) setLoading(false);
      }
    },
    [tourApi, metaForm, partForm, bindForm, entryForm, reconcileRuleSelectors, message],
  );

  useEffect(() => {
    loadList();
  }, []);

  useEffect(() => {
    if (currentId !== null) loadDetail(currentId);
  }, [currentId, loadDetail]);

  useEffect(() => {
    if (activeTab === "rules" || createOpen) {
      ensureSchema();
    }
  }, [activeTab, createOpen, ensureSchema]);

  useEffect(() => {
    if (createOpen) {
      createForm.setFieldsValue({
        visibility_mode: "public",
        timezone: detail?.timezone || "Asia/Shanghai",
        allowed_group_ids: [],
      });
    }
  }, [createOpen, createForm, detail?.timezone]);

  // Tab loaders
  const loadMembers = useCallback(async () => {
    if (!detail) return;
    try {
      const res = await tourApi<any>(`members?${new URLSearchParams({ id: String(detail.id) })}`);
      setMembersData(res);
    } catch (err: any) {
      message.error(err.message);
    }
  }, [detail, tourApi, message]);

  const loadParticipants = useCallback(async () => {
    if (!detail) return;
    try {
      const res = await tourApi<any>(
        `participants?${new URLSearchParams({
          id: String(detail.id),
          stage: partStage,
          offset: String((partPage - 1) * 20),
          limit: "20",
        })}`,
      );
      setPartData(res);
    } catch (err: any) {
      message.error(err.message);
    }
  }, [detail, partStage, partPage, tourApi, message]);

  const loadParticipantGameScores = useCallback(async () => {
    if (!detail || !scoreStage || !scoreParticipantId || !scoreGame) {
      setParticipantGameScores([]);
      return;
    }
    try {
      const all: any[] = [];
      let offset = 0;
      while (offset <= 10000) {
        const res = await tourApi<any>(
          `scores?${new URLSearchParams({
            id: String(detail.id),
            stage: scoreStage,
            participant_id: String(scoreParticipantId),
            game_id: scoreGame,
            offset: String(offset),
            limit: "50",
          })}`,
        );
        const batch: any[] = res.items || [];
        all.push(...batch);
        if (!res.has_more || batch.length === 0) break;
        offset += 50;
      }
      setParticipantGameScores(all);
    } catch {
      setParticipantGameScores([]);
    }
  }, [detail, scoreStage, scoreParticipantId, scoreGame, tourApi]);

  const loadScoresAndLogs = useCallback(async () => {
    if (!detail) return;
    try {
      const fetchAllStageParticipants = async () => {
        const all: any[] = [];
        let offset = 0;
        while (offset <= 10000) {
          const page = await tourApi<any>(
            `participants?${new URLSearchParams({
              id: String(detail.id),
              stage: scoreStage,
              offset: String(offset),
              limit: "50",
            })}`,
          );
          const batch: any[] = page.items || [];
          all.push(...batch);
          if (!page.has_more || batch.length === 0) break;
          offset += 50;
        }
        return all;
      };
      const [allParticipants, sRes, lRes] = await Promise.all([
        fetchAllStageParticipants(),
        tourApi<any>(
          `scores?${new URLSearchParams({
            id: String(detail.id),
            stage: scoreStage,
            offset: String((scorePage - 1) * 20),
            limit: "20",
          })}`,
        ),
        tourApi<any>(
          `score-logs?${new URLSearchParams({
            id: String(detail.id),
            stage: scoreStage,
            offset: String((logPage - 1) * 20),
            limit: "20",
          })}`,
        ),
      ]);
      setScoreParticipants(allParticipants);
      if (!scoreParticipantId && allParticipants[0]?.id) {
        setScoreParticipantId(allParticipants[0].id);
      }
      setScoresData(sRes);
      setLogsData(lRes);
      loadParticipantGameScores();
    } catch (err: any) {
      message.error(err.message);
    }
  }, [
    detail,
    scoreStage,
    scorePage,
    logPage,
    scoreParticipantId,
    tourApi,
    message,
    loadParticipantGameScores,
  ]);

  const loadRanking = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!detail || !rankingId) return;
      try {
        const res = await tourApi<any>(
          `leaderboard?${new URLSearchParams({
            id: String(detail.id),
            leaderboard: rankingId,
          })}`,
          undefined,
          { forceRefresh, onMeta: setSnapshotMeta },
        );
        setRankingData(res);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      }
    },
    [detail, rankingId, tourApi, message],
  );

  useEffect(
    () =>
      onManagementEvent("snapshot", (ev) => {
        if (!ev.modules.includes("tournament")) return;
        loadList(undefined, false, true);
        if (activeTab === "rankings") {
          loadRanking(false, true);
        }
      }),
    [activeTab, loadList, loadRanking],
  );

  const perms = new Set<string>(detail?.permissions || []);
  const canManageEvent = perms.has("manage_event");
  const canManageParticipants = perms.has("manage_participants");
  const canSubmitScore = perms.has("submit_score");
  const canOverride = perms.has("override_score");
  const canScore = canSubmitScore || canOverride;
  const canSync = perms.has("sync_score");

  useEffect(() => {
    if (!detail) return;
    if (activeTab === "members" && canManageEvent) loadMembers();
    else if (activeTab === "participants" && canManageParticipants && partStage) loadParticipants();
    else if (activeTab === "scoring" && canScore && scoreStage) loadScoresAndLogs();
    else if (activeTab === "rankings" && rankingId) loadRanking();
  }, [
    activeTab,
    detail,
    canManageEvent,
    canManageParticipants,
    canScore,
    partStage,
    partPage,
    scoreStage,
    scorePage,
    logPage,
    rankingId,
  ]);

  useEffect(() => {
    if (!detail) return;
    if (
      (activeTab === "members" && !canManageEvent) ||
      (activeTab === "participants" && !canManageParticipants) ||
      (activeTab === "scoring" && !canScore)
    ) {
      setActiveTab("overview");
    }
  }, [detail, activeTab, canManageEvent, canManageParticipants, canScore]);

  const stages: any[] = detail?.rule_spec?.stages || [];
  const tracks: any[] = detail?.rule_spec?.tracks || [];
  const games: any[] = detail?.rule_spec?.games || [];
  const boards: any[] = detail?.rule_spec?.leaderboards || [];

  const sbRule = ruleDraft && typeof ruleDraft === "object" ? ruleDraft : detail?.rule_spec;
  const sbStages: any[] = sbRule?.stages || [];
  const sbTracks: any[] = sbRule?.tracks || [];
  const sbGames: any[] = sbRule?.games || [];
  const sbStageSpec = sbStages.find((s) => s.stage_id === sbStage);
  const sbTasks: any[] = sbStageSpec?.track_pools?.[sbTrack]?.[sbGame] || [];
  const sbTaskKey = sbTasks.map((t) => t.task_id).join(",");
  useEffect(() => {
    if (!sbTasks.length) {
      if (sbTask) setSbTask("");
    } else if (!sbTasks.some((t) => t.task_id === sbTask)) {
      setSbTask(sbTasks[0].task_id);
    }
  }, [sbStage, sbTrack, sbGame, sbTaskKey]);

  const scoreStageSpec = stages.find((s) => s.stage_id === scoreStage);
  const currentScoringParticipant = scoreParticipants.find((p) => p.id === scoreParticipantId);
  const currentScoringSelectedGames: string[] = Array.isArray(
    currentScoringParticipant?.stage_entry?.selected_games,
  )
    ? currentScoringParticipant.stage_entry.selected_games
    : [];
  const scoreMinGames: number = Number(scoreStageSpec?.game_selection?.min_games ?? 1);
  const scoreMaxGames: number = Number(scoreStageSpec?.game_selection?.max_games ?? 1);
  const scoreTrackId = currentScoringParticipant?.stage_entry?.track_id || tracks[0]?.track_id || "";
  const scoreTrackSpec = tracks.find((t) => t.track_id === scoreTrackId);
  const scoreTasks: any[] = scoreStageSpec?.track_pools?.[scoreTrackId]?.[scoreGame] || [];
  const scoreTaskKey = scoreTasks.map((t) => t.task_id).join(",");
  useEffect(() => {
    if (
      currentScoringParticipant &&
      currentScoringSelectedGames.length > 0 &&
      !currentScoringSelectedGames.includes(scoreGame)
    ) {
      setScoreGame(currentScoringSelectedGames[0]);
    }
  }, [scoreParticipantId, currentScoringParticipant?.stage_entry?.selected_games?.join(",")]);
  useEffect(() => {
    if (!scoreTasks.length) {
      if (scoreTask) setScoreTask("");
    } else if (!scoreTasks.some((t) => t.task_id === scoreTask)) {
      setScoreTask(scoreTasks[0].task_id);
    }
  }, [scoreStage, scoreTrackId, scoreGame, scoreTaskKey]);

  useEffect(() => {
    if (!detail || activeTab !== "scoring" || !canScore) return;
    loadParticipantGameScores();
  }, [
    detail,
    activeTab,
    canScore,
    scoreStage,
    scoreParticipantId,
    scoreGame,
    loadParticipantGameScores,
  ]);

  const activeGameSpec = games.find((g) => g.game_id === scoreGame);
  const activeTaskSpec = scoreTasks.find((t) => t.task_id === scoreTask);
  const activeInputFields: any[] =
    activeTaskSpec?.input_fields_override || activeGameSpec?.input_fields || [];
  const participantById = new Map<number, any>(scoreParticipants.map((p) => [p.id, p]));
  const gameNameById = new Map<string, string>(games.map((g) => [g.game_id, g.name || g.game_id]));
  const taskTitleByKey = new Map<string, string>();
  for (const trackPool of Object.values<any>(scoreStageSpec?.track_pools || {})) {
    for (const [gid, taskList] of Object.entries<any[]>(trackPool || {})) {
      for (const item of taskList || []) {
        taskTitleByKey.set(`${gid}:${item.task_id}`, item.title || item.task_id);
      }
    }
  }
  const activeScoreByTask = new Map<string, any>();
  for (const rec of participantGameScores) {
    if (
      rec.participant_id === scoreParticipantId &&
      rec.game_id === scoreGame &&
      rec.status === "active"
    ) {
      activeScoreByTask.set(rec.task_id, rec);
    }
  }

  const normalizeGroupIds = (value: unknown): string[] =>
    Array.isArray(value)
      ? Array.from(new Set(value.map((x) => String(x || "").trim()).filter(Boolean)))
      : splitList(String(value || ""));

  const botGroupOptions = (() => {
    const options: any[] = [];
    const seen = new Set<string>();
    for (const g of listData?.groups || []) {
      const gid = String(g.id);
      seen.add(gid);
      const bestName =
        (!isPlaceholderGroupName(g.name, gid) ? g.name : "") ||
        directory.groupName(g.subject_uuid, gid, g.legacy_group, g.group_openid) ||
        g.name ||
        gid;
      const display = bestName && bestName !== gid ? `${bestName} (${gid})` : gid;
      options.push({
        value: gid,
        label: display,
        name: bestName,
        adapter: g.adapter,
        memberCount: g.member_count,
        searchText: `${bestName} ${gid} ${g.subject_uuid || ""} ${g.group_openid || ""} ${g.legacy_group || ""}`.toLowerCase(),
      });
    }
    for (const rawId of detail?.allowed_group_ids || []) {
      const gid = String(rawId || "").trim();
      if (!gid || seen.has(gid)) continue;
      seen.add(gid);
      const resolved = directory.groupName(gid);
      if (resolved) {
        options.push({
          value: gid,
          label: `${resolved} (${gid})`,
          name: resolved,
          searchText: `${resolved} ${gid}`.toLowerCase(),
        });
      }
    }
    return options;
  })();

  const renderUserLabel = (rawId?: string | null) => {
    const clean = String(rawId || "").trim();
    if (!clean) return <Text type="secondary">—</Text>;
    const nick = directory.userName(clean);
    if (!nick || nick === clean) {
      return (
        <Text className="dr-mono" style={{ wordBreak: "break-all" }}>
          {clean}
        </Text>
      );
    }
    return (
      <div>
        <Text strong>{nick}</Text>
        <div>
          <Text type="secondary" className="dr-mono" style={{ fontSize: 11, wordBreak: "break-all" }}>
            {clean}
          </Text>
        </div>
      </div>
    );
  };

  const renderGroupOption = (option: any) => (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
      <div>
        <Text strong>{option.data.name || option.data.label}</Text>
        <div>
          <Text type="secondary" className="dr-mono" style={{ fontSize: 11 }}>
            {option.data.value}
            {option.data.memberCount ? ` · ${option.data.memberCount}人` : ""}
          </Text>
        </div>
      </div>
      {option.data.adapter ? (
        <Tag
          color={option.data.adapter === "onebot" ? "blue" : "cyan"}
          style={{ marginInlineEnd: 0 }}
        >
          {option.data.adapter === "onebot" ? "OneBot" : "QQ 官方"}
        </Tag>
      ) : null}
    </div>
  );

  useEffect(() => {
    setScoreValidationShown(false);
  }, [scoreParticipantId, scoreGame, scoreTask]);

  const handleCreateSubmit = async (values: any) => {
    if (createRuleJsonError) {
      message.error(`规则 JSON 存在错误，无法创建赛事：${createRuleJsonError}`);
      return;
    }
    if (createRuleErrors.length > 0) {
      const first = createRuleErrors[0];
      message.error(
        `规则配置存在 ${createRuleErrors.length} 处错误，请先修正：${first.location} — ${first.message}`,
      );
      return;
    }
    setCreating(true);
    try {
      const created = await tourApi<any>("create", {
        slug: values.slug.trim(),
        name: values.name.trim(),
        description: values.description || "",
        visibility_mode: values.visibility_mode || "public",
        allowed_group_ids: normalizeGroupIds(values.allowed_group_ids),
        timezone: values.timezone?.trim() || "Asia/Shanghai",
        rule_spec: createRuleSpec,
      });
      message.success("赛事已创建");
      setCreateOpen(false);
      createForm.resetFields();
      setCreateRuleSpec(JSON.parse(JSON.stringify(TEMPLATE_8_PICK_3)));
      setCreateRuleJsonError("");
      setCreateEditorKey((k) => k + 1);
      await loadList(created.id);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setCreating(false);
    }
  };

  const handleSaveMeta = async (values: any) => {
    if (!detail) return;
    setSavingMeta(true);
    try {
      const updated = await tourApi<any>("update-meta", {
        id: detail.id,
        expected_version: detail.rule_version,
        name: values.name.trim(),
        description: values.description || "",
        status: values.status,
        visibility_mode: values.visibility_mode,
        allowed_group_ids: normalizeGroupIds(values.allowed_group_ids),
        timezone: values.timezone?.trim() || "Asia/Shanghai",
      });
      setDetail(updated);
      await loadList(updated.id);
      message.success("元数据已保存");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSavingMeta(false);
    }
  };

  const handleSaveRule = async () => {
    if (!detail) return;
    if (ruleJsonError) {
      message.error(`规则 JSON 存在错误，已阻止保存：${ruleJsonError}`);
      return;
    }
    if (ruleErrors.length > 0) {
      const first = ruleErrors[0];
      message.error(
        `规则配置存在 ${ruleErrors.length} 处错误，已阻止保存：${first.location} — ${first.message}`,
      );
      return;
    }
    setSavingRule(true);
    try {
      const updated = await tourApi<any>("update-rule", {
        id: detail.id,
        expected_version: detail.rule_version,
        rule_spec: ruleDraft,
      });
      setDetail(updated);
      setRuleDraft(JSON.parse(JSON.stringify(updated.rule_spec || {})));
      reconcileRuleSelectors(updated.rule_spec, false);
      await loadList(updated.id);
      message.success("规则已保存");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSavingRule(false);
    }
  };

  const scoreRequestBody = () => {
    const raw: Record<string, any> = {};
    for (const f of activeInputFields) {
      const v = scorePayload[f.key];
      if (f.field_type === "boolean") raw[f.key] = Boolean(v);
      else if (f.field_type === "number" || f.field_type === "integer") {
        if (v !== undefined && v !== null && v !== "") raw[f.key] = Number(v);
      } else if (v !== undefined && v !== "") {
        raw[f.key] = v;
      }
    }
    return {
      id: detail.id,
      stage_id: scoreStage,
      participant_id: Number(scoreParticipantId),
      game_id: scoreGame,
      task_id: scoreTask,
      raw_payload: raw,
    };
  };

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Card size="small">
        <Space wrap style={{ width: "100%", justifyContent: "space-between" }}>
          <Space wrap>
            <TrophyOutlined />
            <Select
              style={{ minWidth: 200, maxWidth: "100%" }}
              placeholder="选择赛事"
              value={currentId ?? undefined}
              onChange={(val) => setCurrentId(Number(val))}
              options={(listData?.items || []).map((item: any) => ({
                value: item.id,
                label: `${item.name} · ${item.slug}`,
              }))}
            />
            {detail ? (
              <Tag color={EVENT_STATUS_META[detail.status]?.color || "default"}>
                {EVENT_STATUS_META[detail.status]?.label || detail.status}
              </Tag>
            ) : null}
            {detail ? (
              <Text type="secondary" style={{ fontSize: 12 }}>
                我的权限：
                {(detail.permissions || []).length
                  ? (detail.permissions || [])
                      .map((p: string) => TOURNAMENT_PERM_META[p]?.label || p)
                      .join(" / ")
                  : "只读查看"}
              </Text>
            ) : null}
          </Space>

          <Space>
            <SnapshotStatusTag meta={snapshotMeta} />
            <Button
              icon={<ReloadOutlined />}
              loading={loading}
              onClick={() => {
                loadList(undefined, true);
                if (currentId !== null) loadDetail(currentId, true);
              }}
            >
              刷新
            </Button>
            {listData?.can_create ? (
              <Button
                type="primary"
                icon={<PlusOutlined />}
                onClick={() => setCreateOpen(true)}
              >
                新建赛事
              </Button>
            ) : null}
          </Space>
        </Space>
      </Card>

      {!detail ? (
        <Card>
          <Empty
            description={
              listData?.items?.length ? "请选择赛事" : "暂无可管理的赛事，点击右上角新建"
            }
          />
        </Card>
      ) : (
        <Card>
          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            items={[
              {
                key: "overview",
                label: "总览与元数据",
                children: (
                  <Row gutter={[16, 16]}>
                    {canManageEvent ? (
                      <Col xs={24} lg={14}>
                        <Card size="small" title="编辑赛事元数据">
                          <Form form={metaForm} layout="vertical" onFinish={handleSaveMeta}>
                            <Row gutter={12}>
                              <Col xs={24} sm={12}>
                                <Form.Item
                                  label="名称"
                                  name="name"
                                  rules={[
                                    { required: true, message: "请输入赛事名称" },
                                    { whitespace: true, message: "赛事名称不能为空" },
                                  ]}
                                >
                                  <Input />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="状态" name="status">
                                  <Select
                                    options={[
                                      { value: "draft", label: "草稿" },
                                      { value: "registration", label: "报名中" },
                                      { value: "active", label: "进行中" },
                                      { value: "frozen", label: "冻结" },
                                      { value: "archived", label: "已归档" },
                                    ]}
                                  />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="可见性" name="visibility_mode">
                                  <Select options={VISIBILITY_OPTIONS} />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="时区" name="timezone">
                                  <Input />
                                </Form.Item>
                              </Col>
                            </Row>
                            <Form.Item
                              label="允许群聊（仅「指定群可见」时生效，支持下拉选择或手动输入）"
                              name="allowed_group_ids"
                            >
                              <Select
                                mode="tags"
                                allowClear
                                showSearch
                                optionFilterProp="searchText"
                                placeholder="下拉选择 Bot 已加入的群，或输入群号 / group_openid"
                                options={botGroupOptions}
                                optionRender={renderGroupOption}
                              />
                            </Form.Item>
                            <Form.Item label="简介" name="description">
                              <Input.TextArea rows={3} />
                            </Form.Item>
                            <Button
                              type="primary"
                              htmlType="submit"
                              icon={<SaveOutlined />}
                              loading={savingMeta}
                            >
                              保存元数据
                            </Button>
                          </Form>
                        </Card>
                      </Col>
                    ) : null}

                    <Col xs={24} lg={canManageEvent ? 10 : 24}>
                      <Space direction="vertical" size={16} style={{ width: "100%" }}>
                        <Card size="small" title="基本信息">
                          <Descriptions size="small" column={1} bordered>
                            <Descriptions.Item label="名称">{detail.name}</Descriptions.Item>
                            <Descriptions.Item label="短码">{detail.slug}</Descriptions.Item>
                            <Descriptions.Item label="简介">{detail.description || "—"}</Descriptions.Item>
                            <Descriptions.Item label="规则版本">
                              v{detail.rule_version}
                            </Descriptions.Item>
                            <Descriptions.Item label="创建者">
                              {renderUserLabel(detail.created_by)}
                            </Descriptions.Item>
                            <Descriptions.Item label="更新时间">
                              {detail.updated_at || "—"}
                            </Descriptions.Item>
                          </Descriptions>
                        </Card>

                        {canManageEvent ? (
                          <Card size="small" title="全量重算">
                            <Space direction="vertical" style={{ width: "100%" }}>
                              <Select
                                style={{ width: "100%" }}
                                value={recalcStage}
                                onChange={setRecalcStage}
                                options={stages.map((s) => ({
                                  value: s.stage_id,
                                  label: s.name || s.stage_id,
                                }))}
                              />
                              <Button
                                loading={recalcBusy}
                                onClick={async () => {
                                  setRecalcBusy(true);
                                  try {
                                    const r = await tourApi<any>("recalculate", {
                                      id: detail.id,
                                      stage_id: recalcStage,
                                    });
                                    message.success(
                                      `重算完成：更新 ${r.updated_count}，未变 ${r.unchanged_count}，跳过 ${r.skipped_count}`,
                                    );
                                  } catch (err: any) {
                                    message.error(err.message);
                                  } finally {
                                    setRecalcBusy(false);
                                  }
                                }}
                              >
                                重算所选阶段
                              </Button>
                            </Space>
                          </Card>
                        ) : null}
                      </Space>
                    </Col>
                  </Row>
                ),
              },
              {
                key: "rules",
                label: "规则与曲库",
                children: (
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Row gutter={[12, 12]}>
                      {tracks.map((track) => (
                        <Col xs={24} lg={12} key={track.track_id}>
                          <Card size="small" title={`赛道曲库预览：${track.name || track.track_id}`}>
                            {stages.map((stage) => {
                              const pool = stage.track_pools?.[track.track_id];
                              if (!pool) return null;
                              return (
                                <div key={stage.stage_id} style={{ marginBottom: 12 }}>
                                  <Tag color="blue" style={{ marginBottom: 8 }}>
                                    {stage.name || stage.stage_id}
                                  </Tag>
                                  <Row gutter={[8, 8]}>
                                    {Object.entries<any[]>(pool).map(([gid, tasks]) => {
                                      const g = games.find((x) => x.game_id === gid);
                                      return (
                                        <Col xs={24} sm={12} key={gid}>
                                          <Card
                                            size="small"
                                            type="inner"
                                            title={g?.name || gid}
                                          >
                                            <Space direction="vertical" size={6}>
                                              {tasks.map((task) => {
                                                const img = safeImageUrl(task.jacket_url);
                                                return (
                                                  <Space key={task.task_id} align="center" wrap size={6}>
                                                    {img ? (
                                                      <Image
                                                        width={36}
                                                        height={36}
                                                        src={img}
                                                        style={{ borderRadius: 6, objectFit: "cover" }}
                                                      />
                                                    ) : null}
                                                    <Text style={{ fontSize: 12 }}>
                                                      {task.title || task.task_id}
                                                      {task.subtitle ? ` · ${task.subtitle}` : ""}
                                                    </Text>
                                                    {task.chart_ref ? (
                                                      <Tag color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                                        {task.chart_ref.game_code} #{task.chart_ref.song_id}
                                                      </Tag>
                                                    ) : null}
                                                  </Space>
                                                );
                                              })}
                                            </Space>
                                          </Card>
                                        </Col>
                                      );
                                    })}
                                  </Row>
                                </div>
                              );
                            })}
                          </Card>
                        </Col>
                      ))}
                    </Row>

                    {canManageEvent ? (
                      <>
                        <Card
                          size="small"
                          title="规则配置编辑器"
                          extra={
                            <Button
                              type="primary"
                              icon={<SaveOutlined />}
                              loading={savingRule}
                              onClick={handleSaveRule}
                            >
                              保存规则
                            </Button>
                          }
                        >
                          <RuleSchemaEditor
                            key={detail.id}
                            schema={rulesSchema}
                            schemaLoading={schemaLoading}
                            schemaError={schemaError}
                            value={ruleDraft}
                            onChange={setRuleDraft}
                            onJsonErrorChange={setRuleJsonError}
                            onValidationChange={setRuleErrors}
                            providers={listData?.providers || []}
                            catalogGames={catalogGames}
                            onSearchCatalog={handleSearchCatalog}
                          />
                        </Card>

                        <Card size="small" title="规则试算沙盒">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Row gutter={[12, 12]}>
                          <Col xs={12} sm={6}>
                            <Select
                              style={{ width: "100%" }}
                              value={sbStage}
                              onChange={setSbStage}
                              options={sbStages.map((s) => ({
                                value: s.stage_id,
                                label: s.name || s.stage_id,
                              }))}
                            />
                          </Col>
                          <Col xs={12} sm={6}>
                            <Select
                              style={{ width: "100%" }}
                              value={sbTrack}
                              onChange={setSbTrack}
                              options={sbTracks.map((t) => ({
                                value: t.track_id,
                                label: t.name || t.track_id,
                              }))}
                            />
                          </Col>
                          <Col xs={12} sm={6}>
                            <Select
                              style={{ width: "100%" }}
                              value={sbGame}
                              onChange={setSbGame}
                              options={sbGames.map((g) => ({
                                value: g.game_id,
                                label: g.name || g.game_id,
                              }))}
                            />
                          </Col>
                          <Col xs={12} sm={6}>
                            <Select
                              style={{ width: "100%" }}
                              value={sbTask}
                              onChange={setSbTask}
                              options={sbTasks.map((t) => ({
                                value: t.task_id,
                                label: t.title || t.task_id,
                              }))}
                            />
                          </Col>
                        </Row>
                        <Input.TextArea
                          className="dr-mono"
                          rows={3}
                          value={sbPayload}
                          onChange={(e) => setSbPayload(e.target.value)}
                          placeholder='原始成绩 JSON，例如 {"difficulty":"4","score":100.6}'
                        />
                        <Button
                          onClick={async () => {
                            if (ruleJsonError) {
                              message.error(`规则 JSON 存在错误，无法试算：${ruleJsonError}`);
                              return;
                            }
                            try {
                              const res = await tourApi("test-rule", {
                                id: detail.id,
                                rule_spec: ruleDraft,
                                stage_id: sbStage,
                                track_id: sbTrack,
                                game_id: sbGame,
                                task_id: sbTask,
                                raw_payload: JSON.parse(sbPayload),
                              });
                              setSbResult(res);
                            } catch (err: any) {
                              message.error(err.message);
                            }
                          }}
                        >
                          执行试算
                        </Button>
                        {sbResult ? (
                          <Alert
                            type="info"
                            message={`试算总分：${sbResult.total_points}`}
                            description={
                              <pre className="dr-pre">
                                {JSON.stringify(
                                  {
                                    components: sbResult.components,
                                    tie_metrics: sbResult.tie_metrics,
                                  },
                                  null,
                                  2,
                                )}
                              </pre>
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>
                      </>
                    ) : null}
                  </Space>
                ),
              },
              ...(canManageEvent
                ? [
                    {
                      key: "members",
                      label: "人员权限",
                children: (
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Table
                      size="small"
                      rowKey="user_id"
                      pagination={false}
                      scroll={{ x: "max-content" }}
                      dataSource={membersData?.items || []}
                      columns={[
                        {
                          title: "用户",
                          dataIndex: "user_id",
                          render: (v: string) => renderUserLabel(v),
                        },
                        {
                          title: "角色预设",
                          dataIndex: "role_preset",
                          render: (v: string) => <Tag>{ROLE_PRESET_LABELS[v] || v}</Tag>,
                        },
                        {
                          title: "权限点",
                          dataIndex: "permissions",
                          render: (perms: string[]) => (
                            <Space wrap>
                              {(perms || []).map((p) => (
                                <Tag key={p} color="blue">
                                  {TOURNAMENT_PERM_META[p]?.label || p}
                                </Tag>
                              ))}
                            </Space>
                          ),
                        },
                        {
                          title: "授权人",
                          dataIndex: "granted_by",
                          render: (v: string) => renderUserLabel(v),
                        },
                        {
                          title: "操作",
                          width: 90,
                          render: (_, m: any) => (
                            <Popconfirm
                              title={`移除成员 ${m.user_id}？`}
                              onConfirm={async () => {
                                try {
                                  await tourApi("member-remove", {
                                    id: detail.id,
                                    user_id: m.user_id,
                                  });
                                  message.success("成员已移除");
                                  loadMembers();
                                } catch (err: any) {
                                  message.error(err.message);
                                }
                              }}
                            >
                              <Button size="small" danger>
                                移除
                              </Button>
                            </Popconfirm>
                          ),
                        },
                      ]}
                    />

                    <Card size="small" title="新增 / 更新赛事成员">
                      <Form
                        form={memberForm}
                        layout="vertical"
                        initialValues={{
                          role_preset: "scorer",
                          permissions: membersData?.role_presets?.scorer || ["submit_score"],
                        }}
                        onFinish={async (v) => {
                          try {
                            await tourApi("member-upsert", {
                              id: detail.id,
                              user_id: v.user_id.trim(),
                              role_preset: v.role_preset,
                              permissions: v.permissions || [],
                            });
                            message.success("成员已保存");
                            memberForm.resetFields(["user_id"]);
                            loadMembers();
                          } catch (err: any) {
                            message.error(err.message);
                          }
                        }}
                      >
                        <Row gutter={12}>
                          <Col xs={24} sm={12}>
                            <Form.Item
                              label="用户 ID"
                              name="user_id"
                              rules={[{ required: true, message: "请输入用户 ID" }]}
                            >
                              <Input placeholder="QQ 号 / OpenID / UUID" />
                            </Form.Item>
                          </Col>
                          <Col xs={24} sm={12}>
                            <Form.Item label="角色预设" name="role_preset">
                              <Select
                                options={Object.keys(membersData?.role_presets || { scorer: [] }).map(
                                  (k) => ({ value: k, label: ROLE_PRESET_LABELS[k] || k }),
                                )}
                                onChange={(preset) => {
                                  const vals = membersData?.role_presets?.[preset] || [];
                                  memberForm.setFieldValue("permissions", vals);
                                }}
                              />
                            </Form.Item>
                          </Col>
                        </Row>
                        <Form.Item label="细粒度权限点" name="permissions">
                          <Checkbox.Group
                            options={ALL_PERMS.map((p) => ({
                              value: p,
                              label: `${TOURNAMENT_PERM_META[p]?.label || p}（${TOURNAMENT_PERM_META[p]?.description || p}）`,
                            }))}
                          />
                        </Form.Item>
                        <Button type="primary" htmlType="submit">
                          保存成员
                        </Button>
                      </Form>
                    </Card>
                  </Space>
                ),
              },
                  ]
                : []),
              ...(canManageParticipants
                ? [
                    {
                      key: "participants",
                      label: "选手与队伍",
                children: (
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Space wrap>
                      <Text strong>查看阶段：</Text>
                      <Select
                        style={{ width: 200, maxWidth: "100%" }}
                        value={partStage}
                        onChange={(v) => {
                          setPartStage(v);
                          setPartPage(1);
                        }}
                        options={stages.map((s) => ({
                          value: s.stage_id,
                          label: s.name || s.stage_id,
                        }))}
                      />
                    </Space>

                    <Card size="small" title={`队伍列表（${(partData?.teams || []).length}）`}>
                      <Space wrap>
                        {(partData?.teams || []).length ? (
                          partData.teams.map((t: any) => (
                            <Tag key={t.id} color="geekblue">
                              {t.name}（{t.code} / #{t.id}）
                            </Tag>
                          ))
                        ) : (
                          <Text type="secondary">暂无队伍</Text>
                        )}
                      </Space>
                    </Card>

                    <Table
                      size="small"
                      rowKey="id"
                      pagination={false}
                      scroll={{ x: "max-content" }}
                      dataSource={partData?.items || []}
                      columns={[
                        { title: "ID", dataIndex: "id", width: 70 },
                        { title: "显示名", dataIndex: "display_name" },
                        {
                          title: "QQ / 用户",
                          dataIndex: "user_id",
                          render: (v) => v || "未绑定",
                        },
                        {
                          title: "赛道",
                          render: (_, p: any) =>
                            p.stage_entry?.track_id || p.default_track_id || "—",
                        },
                        { title: "队伍 ID", dataIndex: "team_id", render: (v) => v ?? "—" },
                        {
                          title: "状态",
                          dataIndex: "status",
                          render: (v: string) => {
                            const meta = PARTICIPANT_STATUS_META[v];
                            return <Tag color={meta?.color || "default"}>{meta?.label || v}</Tag>;
                          },
                        },
                        {
                          title: "阶段选游",
                          render: (_, p: any) =>
                            (p.stage_entry?.selected_games || []).join(", ") || "—",
                        },
                        {
                          title: "锁定",
                          render: (_, p: any) =>
                            p.stage_entry?.selection_locked ? (
                              <Tag color="orange">已锁定</Tag>
                            ) : (
                              "未锁"
                            ),
                        },
                      ]}
                    />

                    {(partData?.total || 0) > 20 ? (
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <Pagination
                          current={partPage}
                          pageSize={20}
                          total={partData.total}
                          showSizeChanger={false}
                          onChange={setPartPage}
                        />
                      </div>
                    ) : null}

                    <Row gutter={[16, 16]}>
                      <Col xs={24} lg={12}>
                        <Card size="small" title="新增 / 编辑选手">
                          <Form
                            form={partForm}
                            layout="vertical"
                            initialValues={{ status: "active", track_id: tracks[0]?.track_id }}
                            onFinish={async (v) => {
                              try {
                                const isEdit =
                                  v.participant_id !== undefined &&
                                  v.participant_id !== null &&
                                  v.participant_id !== "";
                                const body: Record<string, any> = {
                                  id: detail.id,
                                  participant_id: isEdit ? Number(v.participant_id) : undefined,
                                  display_name: v.display_name.trim(),
                                  track_id: v.track_id,
                                  team_id:
                                    v.team_id !== undefined && v.team_id !== null && v.team_id !== ""
                                      ? Number(v.team_id)
                                      : null,
                                  status: v.status,
                                };
                                const trimmedUid = v.user_id?.trim() || "";
                                if (!isEdit || trimmedUid) {
                                  body.user_id = trimmedUid || null;
                                }
                                await tourApi("participant-upsert", body);
                                message.success("选手已保存");
                                partForm.resetFields(["participant_id", "display_name", "user_id"]);
                                loadParticipants();
                              } catch (err: any) {
                                message.error(err.message);
                              }
                            }}
                          >
                            <Row gutter={8}>
                              <Col xs={24} sm={12}>
                                <Form.Item label="选手 ID（留空新建）" name="participant_id">
                                  <InputNumber
                                    style={{ width: "100%" }}
                                    min={1}
                                    precision={0}
                                    placeholder="留空表示新建"
                                  />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item
                                  label="显示名"
                                  name="display_name"
                                  rules={[{ required: true, message: "请输入显示名" }]}
                                >
                                  <Input />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="绑定用户 ID（可选）" name="user_id">
                                  <Input placeholder="留空不修改已有绑定" />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="赛道" name="track_id">
                                  <Select
                                    options={tracks.map((t) => ({
                                      value: t.track_id,
                                      label: t.name || t.track_id,
                                    }))}
                                  />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="队伍 ID（可选）" name="team_id">
                                  <InputNumber
                                    style={{ width: "100%" }}
                                    min={1}
                                    precision={0}
                                    placeholder="留空表示无队伍"
                                  />
                                </Form.Item>
                              </Col>
                              <Col xs={24} sm={12}>
                                <Form.Item label="状态" name="status">
                                  <Select
                                    options={[
                                      { value: "active", label: "正常参赛" },
                                      { value: "withdrawn", label: "已退赛" },
                                      { value: "disqualified", label: "取消资格" },
                                    ]}
                                  />
                                </Form.Item>
                              </Col>
                            </Row>
                            <Button type="primary" htmlType="submit">
                              保存选手
                            </Button>
                          </Form>
                        </Card>
                      </Col>

                      <Col xs={24} lg={12}>
                        <Space direction="vertical" size={16} style={{ width: "100%" }}>
                          <Card size="small" title="新增 / 更新队伍">
                            <Form
                              form={teamForm}
                              layout="inline"
                              style={{ rowGap: 8 }}
                              onFinish={async (v) => {
                                try {
                                  await tourApi("team-upsert", {
                                    id: detail.id,
                                    name: v.name.trim(),
                                    code: v.code.trim(),
                                  });
                                  message.success("队伍已保存");
                                  teamForm.resetFields();
                                  loadParticipants();
                                } catch (err: any) {
                                  message.error(err.message);
                                }
                              }}
                            >
                              <Form.Item
                                name="name"
                                rules={[{ required: true, message: "请输入队名" }]}
                              >
                                <Input placeholder="队伍名称" />
                              </Form.Item>
                              <Form.Item
                                name="code"
                                rules={[{ required: true, message: "请输入队伍代码" }]}
                              >
                                <Input placeholder="队伍代码（必填，如 TEAM-A）" />
                              </Form.Item>
                              <Button type="primary" htmlType="submit">
                                保存队伍
                              </Button>
                            </Form>
                          </Card>

                          <Card size="small" title="快捷绑定身份 / 阶段选游">
                            <Form
                              form={bindForm}
                              layout="inline"
                              style={{ rowGap: 8, marginBottom: 12 }}
                              onFinish={async (v) => {
                                try {
                                  await tourApi("participant-bind", {
                                    id: detail.id,
                                    participant_id: Number(v.participant_id),
                                    user_id: v.user_id?.trim() || null,
                                  });
                                  message.success("身份绑定已更新");
                                  loadParticipants();
                                } catch (err: any) {
                                  message.error(err.message);
                                }
                              }}
                            >
                              <Form.Item
                                name="participant_id"
                                rules={[{ required: true, message: "选手 ID" }]}
                              >
                                <InputNumber
                                  style={{ width: 110 }}
                                  min={1}
                                  precision={0}
                                  placeholder="选手 ID"
                                />
                              </Form.Item>
                              <Form.Item name="user_id">
                                <Input placeholder="QQ/OpenID（留空解绑）" />
                              </Form.Item>
                              <Button htmlType="submit">更新绑定</Button>
                            </Form>

                            <Divider style={{ margin: "10px 0" }} />

                            <Form
                              form={entryForm}
                              layout="vertical"
                              initialValues={{ lock: false, selected_games: [] }}
                              onFinish={async (v) => {
                                try {
                                  const selectedGames = Array.isArray(v.selected_games)
                                    ? v.selected_games
                                    : splitList(v.selected_games);
                                  await tourApi("stage-entry-update", {
                                    id: detail.id,
                                    stage_id: partStage,
                                    participant_id: Number(v.participant_id),
                                    selected_games: selectedGames,
                                    track_id: v.track_id || null,
                                    lock: Boolean(v.lock),
                                  });
                                  message.success("阶段选游已更新");
                                  loadParticipants();
                                } catch (err: any) {
                                  message.error(err.message);
                                }
                              }}
                            >
                              <Row gutter={8}>
                                <Col xs={24} sm={10}>
                                  <Form.Item
                                    label="选手"
                                    name="participant_id"
                                    rules={[{ required: true, message: "请选择选手" }]}
                                  >
                                    <Select
                                      showSearch
                                      optionFilterProp="label"
                                      placeholder="选择选手"
                                      options={(partData?.items || []).map((p: any) => ({
                                        value: p.id,
                                        label: `#${p.id} · ${p.display_name}`,
                                      }))}
                                      onChange={(pid) => {
                                        const found = (partData?.items || []).find(
                                          (p: any) => p.id === pid,
                                        );
                                        if (found) {
                                          entryForm.setFieldsValue({
                                            selected_games: found.stage_entry?.selected_games || [],
                                            track_id: found.stage_entry?.track_id || undefined,
                                            lock: Boolean(found.stage_entry?.selection_locked),
                                          });
                                        }
                                      }}
                                    />
                                  </Form.Item>
                                </Col>
                                <Col xs={24} sm={14}>
                                  <Form.Item label="所选游戏" name="selected_games">
                                    <Select
                                      mode="multiple"
                                      allowClear
                                      placeholder="选择参赛游戏"
                                      options={games.map((g) => ({
                                        value: g.game_id,
                                        label: `${g.name || g.game_id} (${g.game_id})`,
                                      }))}
                                    />
                                  </Form.Item>
                                </Col>
                              </Row>
                              <Space wrap>
                                {tracks.length > 1 ? (
                                  <Form.Item name="track_id" noStyle>
                                    <Select
                                      allowClear
                                      style={{ width: 150 }}
                                      placeholder="赛道（可选）"
                                      options={tracks.map((t) => ({
                                        value: t.track_id,
                                        label: t.name || t.track_id,
                                      }))}
                                    />
                                  </Form.Item>
                                ) : null}
                                <Form.Item name="lock" valuePropName="checked" noStyle>
                                  <Checkbox>锁定选游</Checkbox>
                                </Form.Item>
                                <Button htmlType="submit">保存选游</Button>
                              </Space>
                            </Form>
                          </Card>
                        </Space>
                      </Col>
                    </Row>
                  </Space>
                ),
              },
                  ]
                : []),
              ...(canScore
                ? [
                    {
                      key: "scoring",
                      label: "录分与审计",
                children: (
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card size="small" title="录分预览 / 提交 / 强改">
                      <Space direction="vertical" size={14} style={{ width: "100%" }}>
                        <Row gutter={[12, 12]}>
                          <Col xs={24} sm={6}>
                            <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 4 }}>
                              ① 阶段
                            </Text>
                            <Select
                              style={{ width: "100%" }}
                              value={scoreStage}
                              onChange={(v) => {
                                setScoreStage(v);
                                setScorePage(1);
                                setLogPage(1);
                              }}
                              options={stages.map((s) => ({
                                value: s.stage_id,
                                label: s.name || s.stage_id,
                              }))}
                            />
                          </Col>
                          <Col xs={24} sm={6}>
                            <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 4 }}>
                              ② 选手
                            </Text>
                            <Select
                              showSearch
                              optionFilterProp="label"
                              style={{ width: "100%" }}
                              placeholder="选择选手"
                              value={scoreParticipantId}
                              onChange={setScoreParticipantId}
                              options={scoreParticipants.map((p) => {
                                const selCount = Array.isArray(p.stage_entry?.selected_games)
                                  ? p.stage_entry.selected_games.length
                                  : 0;
                                return {
                                  value: p.id,
                                  label: `#${p.id} · ${p.display_name}（${selCount}/${scoreMinGames}游）`,
                                };
                              })}
                            />
                          </Col>
                          <Col xs={24} sm={6}>
                            <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 4 }}>
                              ③ 参赛游戏
                            </Text>
                            <Select
                              style={{ width: "100%" }}
                              value={scoreGame}
                              onChange={setScoreGame}
                              options={games.map((g) => {
                                const picked = currentScoringSelectedGames.includes(g.game_id);
                                return {
                                  value: g.game_id,
                                  label: `${picked ? "★ " : ""}${g.name || g.game_id}${currentScoringParticipant ? (picked ? "（已选）" : "（未选）") : ""}`,
                                };
                              })}
                            />
                          </Col>
                          <Col xs={24} sm={6}>
                            <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 4 }}>
                              ④ 课题曲
                            </Text>
                            <Select
                              style={{ width: "100%" }}
                              value={scoreTask}
                              onChange={setScoreTask}
                              options={scoreTasks.map((t) => ({
                                value: t.task_id,
                                label: `${t.title || t.task_id}${t.subtitle ? ` · ${t.subtitle}` : ""}`,
                              }))}
                            />
                          </Col>
                        </Row>

                        {currentScoringParticipant ? (
                          <Space wrap size={8}>
                            <Tag color="blue">
                              赛道：{scoreTrackSpec?.name || scoreTrackId || "默认"}
                            </Tag>
                            <Tag
                              color={
                                currentScoringSelectedGames.length >= scoreMinGames
                                  ? "success"
                                  : "warning"
                              }
                            >
                              选游进度：{currentScoringSelectedGames.length}/
                              {scoreMinGames === scoreMaxGames
                                ? scoreMinGames
                                : `${scoreMinGames}~${scoreMaxGames}`}
                            </Tag>
                            {currentScoringSelectedGames.map((gid) => (
                              <Tag
                                key={gid}
                                color={gid === scoreGame ? "processing" : "default"}
                                style={{ cursor: "pointer" }}
                                onClick={() => setScoreGame(gid)}
                              >
                                {gameNameById.get(gid) || gid}
                              </Tag>
                            ))}
                          </Space>
                        ) : null}

                        {currentScoringParticipant &&
                        currentScoringSelectedGames.length < scoreMinGames ? (
                          <Alert
                            type="warning"
                            showIcon
                            message={`该选手当前仅选报 ${currentScoringSelectedGames.length}/${scoreMinGames} 个游戏，普通录分需先选满 ${scoreMinGames} 个游戏（或使用管理员强改）。`}
                          />
                        ) : null}

                        {scoreTasks.length > 0 ? (
                          <div>
                            <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 6 }}>
                              快速切换课题曲（点击卡片即可选中）：
                            </Text>
                            <Row gutter={[8, 8]}>
                              {scoreTasks.map((t) => {
                                const img = safeImageUrl(t.jacket_url);
                                const existingRec = activeScoreByTask.get(t.task_id);
                                const selected = t.task_id === scoreTask;
                                return (
                                  <Col xs={24} sm={12} md={8} key={t.task_id}>
                                    <Card
                                      size="small"
                                      hoverable
                                      onClick={() => setScoreTask(t.task_id)}
                                      style={{
                                        borderColor: selected ? "#1677ff" : undefined,
                                        background: selected ? "rgba(22, 119, 255, 0.06)" : undefined,
                                      }}
                                      styles={{ body: { padding: 10 } }}
                                    >
                                      <Space align="center" size={10} style={{ width: "100%" }}>
                                        {img ? (
                                          <Image
                                            width={40}
                                            height={40}
                                            src={img}
                                            preview={false}
                                            style={{ borderRadius: 6, objectFit: "cover" }}
                                          />
                                        ) : null}
                                        <div style={{ minWidth: 0, flex: 1 }}>
                                          <Text strong ellipsis style={{ display: "block", fontSize: 13 }}>
                                            {t.title || t.task_id}
                                          </Text>
                                          <Space wrap size={4} style={{ marginTop: 2 }}>
                                            {t.subtitle ? (
                                              <Text type="secondary" style={{ fontSize: 11 }}>
                                                {t.subtitle}
                                              </Text>
                                            ) : null}
                                            {existingRec ? (
                                              <Tag color="success" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                                当前 {existingRec.total_points} 分
                                                {existingRec.locked_by_override ? " 🔒" : ""}
                                              </Tag>
                                            ) : (
                                              <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                                未录分
                                              </Tag>
                                            )}
                                          </Space>
                                        </div>
                                      </Space>
                                    </Card>
                                  </Col>
                                );
                              })}
                            </Row>
                          </div>
                        ) : null}

                        {(() => {
                          const scoreFieldErrors = validateScorePayload(
                            activeInputFields,
                            scorePayload,
                          );
                          const validateBeforeScoreAction = (): boolean => {
                            if (!scoreParticipantId || !scoreGame || !scoreTask) {
                              message.warning("请先选择选手、游戏和课题曲");
                              return false;
                            }
                            const firstKey = Object.keys(scoreFieldErrors)[0];
                            if (firstKey) {
                              setScoreValidationShown(true);
                              const fieldObj = activeInputFields.find((item) => item.key === firstKey);
                              message.error(
                                `录分字段「${fieldObj?.label || firstKey}」有误：${scoreFieldErrors[firstKey]}`,
                              );
                              return false;
                            }
                            return true;
                          };
                          return (
                            <>
                              <Row gutter={[12, 12]}>
                                {activeInputFields.map((f) => {
                                  const bounds: string[] = [];
                                  if (f.min_value !== null && f.min_value !== undefined) bounds.push(`≥ ${f.min_value}`);
                                  if (f.max_value !== null && f.max_value !== undefined) bounds.push(`≤ ${f.max_value}`);
                                  const rawVal = scorePayload[f.key];
                                  const hasValue =
                                    rawVal !== undefined && rawVal !== null && rawVal !== "";
                                  const fieldErr =
                                    scoreValidationShown || hasValue
                                      ? scoreFieldErrors[f.key]
                                      : undefined;
                                  return (
                                    <Col xs={24} sm={8} key={f.key}>
                                      <Space size={4} style={{ marginBottom: 4 }}>
                                        <Text strong style={{ fontSize: 12 }}>
                                          {f.required !== false ? "* " : ""}
                                          {f.label || f.key}
                                        </Text>
                                        <Text type="secondary" style={{ fontSize: 11 }}>
                                          ({f.key}{bounds.length ? `，${bounds.join(" 且 ")}` : ""})
                                        </Text>
                                      </Space>
                                      {f.field_type === "enum" ? (
                                        <Select
                                          style={{ width: "100%" }}
                                          status={fieldErr ? "error" : undefined}
                                          placeholder={`请选择${f.label || f.key}`}
                                          value={scorePayload[f.key]}
                                          onChange={(v) =>
                                            setScorePayload((p) => ({ ...p, [f.key]: v }))
                                          }
                                          options={(f.options || []).map((o: string) => ({
                                            value: o,
                                            label: o,
                                          }))}
                                        />
                                      ) : f.field_type === "boolean" ? (
                                        <div style={{ paddingTop: 4 }}>
                                          <Switch
                                            checked={Boolean(scorePayload[f.key])}
                                            onChange={(v) =>
                                              setScorePayload((p) => ({ ...p, [f.key]: v }))
                                            }
                                          />
                                        </div>
                                      ) : (
                                        <InputNumber
                                          style={{ width: "100%" }}
                                          status={fieldErr ? "error" : undefined}
                                          placeholder={`输入${f.label || f.key}`}
                                          min={f.min_value ?? undefined}
                                          max={f.max_value ?? undefined}
                                          precision={f.field_type === "integer" ? 0 : undefined}
                                          value={scorePayload[f.key]}
                                          onChange={(v) =>
                                            setScorePayload((p) => ({ ...p, [f.key]: v }))
                                          }
                                        />
                                      )}
                                      {fieldErr ? (
                                        <div
                                          style={{
                                            color: "#ff4d4f",
                                            fontSize: 11,
                                            marginTop: 2,
                                          }}
                                        >
                                          {fieldErr}
                                        </div>
                                      ) : null}
                                    </Col>
                                  );
                                })}
                              </Row>

                              {canOverride ? (
                                <Row gutter={[12, 8]} align="middle">
                                  <Col xs={24} sm={14}>
                                    <Input
                                      placeholder="强改原因（仅管理员强改时必填）"
                                      value={overrideReason}
                                      onChange={(e) => setOverrideReason(e.target.value)}
                                    />
                                  </Col>
                                  <Col xs={24} sm={10}>
                                    <Checkbox
                                      checked={overrideLock}
                                      onChange={(e) => setOverrideLock(e.target.checked)}
                                    >
                                      强改后锁定记录（防止自动同步覆盖）
                                    </Checkbox>
                                  </Col>
                                </Row>
                              ) : null}

                              <Space wrap>
                                {canSubmitScore ? (
                                  <>
                                    <Button
                                      onClick={async () => {
                                        if (!validateBeforeScoreAction()) return;
                                        try {
                                          const res = await tourApi("score-preview", scoreRequestBody());
                                          setScorePreview(res);
                                        } catch (err: any) {
                                          message.error(err.message);
                                        }
                                      }}
                                    >
                                      试算预览
                                    </Button>
                                    <Button
                                      type="primary"
                                      onClick={async () => {
                                        if (!validateBeforeScoreAction()) return;
                                        try {
                                          const res = await tourApi<any>("score-submit", scoreRequestBody());
                                          message.success(
                                            `已提交：总分 ${res.total_points}，剩余更新 ${res.remaining_quota_after ?? "不限"}`,
                                          );
                                          setScorePreview(res);
                                          setScoreValidationShown(false);
                                          loadScoresAndLogs();
                                        } catch (err: any) {
                                          message.error(err.message);
                                        }
                                      }}
                                    >
                                      提交成绩
                                    </Button>
                                  </>
                                ) : null}
                                {canOverride ? (
                                  <Button
                                    danger
                                    onClick={async () => {
                                      if (!validateBeforeScoreAction()) return;
                                      if (!overrideReason.trim()) {
                                        message.warning("请填写强改原因");
                                        return;
                                      }
                                      try {
                                        const res = await tourApi<any>("score-override", {
                                          ...scoreRequestBody(),
                                          reason: overrideReason.trim(),
                                          lock_record: overrideLock,
                                        });
                                        message.success(`强改完成：总分 ${res.total_points}`);
                                        setScorePreview(res);
                                        setScoreValidationShown(false);
                                        loadScoresAndLogs();
                                      } catch (err: any) {
                                        message.error(err.message);
                                      }
                                    }}
                                  >
                                    管理员强改
                                  </Button>
                                ) : null}
                              </Space>
                            </>
                          );
                        })()}

                        {scorePreview ? (
                          <Alert
                            type={scorePreview.allowed === false ? "error" : "info"}
                            showIcon
                            message={
                              <Space wrap size={8}>
                                <Text strong>
                                  {scorePreview.action === "create"
                                    ? "首次录入"
                                    : scorePreview.action === "update"
                                      ? "更新成绩"
                                      : scorePreview.action === "override"
                                        ? "管理员强改"
                                        : "试算结果"}
                                </Text>
                                <Tag color="blue">单曲总分：{scorePreview.total_points ?? "—"}</Tag>
                                {typeof scorePreview.delta_points === "number" ? (
                                  <Tag color={scorePreview.delta_points >= 0 ? "success" : "warning"}>
                                    变化：{scorePreview.delta_points >= 0 ? "+" : ""}
                                    {scorePreview.delta_points}
                                  </Tag>
                                ) : null}
                                <Tag>
                                  剩余更新：
                                  {scorePreview.remaining_quota_after ?? "不限"}
                                </Tag>
                              </Space>
                            }
                            description={(() => {
                              const previewReason =
                                scorePreview.blocked_reason || scorePreview.reason;
                              const previewComponents =
                                scorePreview.computed?.components || scorePreview.components;
                              const hasComponents =
                                previewComponents &&
                                typeof previewComponents === "object" &&
                                Object.keys(previewComponents).length > 0;
                              return (
                                <Space direction="vertical" size={6} style={{ width: "100%" }}>
                                  {previewReason ? (
                                    <Text type="danger">{previewReason}</Text>
                                  ) : null}
                                  {hasComponents ? (
                                    <Space wrap size={6}>
                                      <Text type="secondary" style={{ fontSize: 12 }}>
                                        换算明细：
                                      </Text>
                                      {Object.entries(previewComponents).map(([k, v]) => (
                                        <Tag key={k}>
                                          {k}: {String(v)}
                                        </Tag>
                                      ))}
                                    </Space>
                                  ) : null}
                                  <details>
                                    <summary style={{ cursor: "pointer", fontSize: 12 }}>
                                      查看完整回执 JSON
                                    </summary>
                                    <pre className="dr-pre" style={{ marginTop: 6 }}>
                                      {JSON.stringify(scorePreview, null, 2)}
                                    </pre>
                                  </details>
                                </Space>
                              );
                            })()}
                          />
                        ) : null}
                      </Space>
                    </Card>

                    <Card size="small" title="成绩记录">
                      <Table
                        size="small"
                        rowKey="id"
                        pagination={false}
                        scroll={{ x: "max-content" }}
                        dataSource={scoresData?.items || []}
                        columns={[
                          { title: "ID", dataIndex: "id", width: 65 },
                          {
                            title: "选手",
                            render: (_, r: any) => {
                              const p = participantById.get(r.participant_id);
                              return p
                                ? `#${r.participant_id} ${p.display_name}`
                                : `#${r.participant_id}`;
                            },
                          },
                          {
                            title: "游戏 / 课题",
                            render: (_, r: any) =>
                              `${gameNameById.get(r.game_id) || r.game_id} / ${taskTitleByKey.get(`${r.game_id}:${r.task_id}`) || r.task_id}`,
                          },
                          {
                            title: "原始成绩",
                            render: (_, r: any) =>
                              r.raw_payload && typeof r.raw_payload === "object"
                                ? Object.entries(r.raw_payload)
                                    .map(([k, v]) => `${k}=${v}`)
                                    .join("，")
                                : "—",
                          },
                          { title: "总分", dataIndex: "total_points" },
                          {
                            title: "状态",
                            dataIndex: "status",
                            render: (v: string) =>
                              v === "voided" ? (
                                <Tag color="default">已作废</Tag>
                              ) : (
                                <Tag color="success">有效</Tag>
                              ),
                          },
                          {
                            title: "锁定",
                            dataIndex: "locked_by_override",
                            render: (v) => (v ? <Tag color="orange">已锁</Tag> : "—"),
                          },
                          ...(canOverride
                            ? [
                                {
                                  title: "操作",
                                  render: (_: any, r: any) => (
                                    <Button
                                      size="small"
                                      danger
                                      disabled={r.status === "voided"}
                                      onClick={() => {
                                        setVoidModal(r);
                                        setVoidReason("");
                                      }}
                                    >
                                      {r.status === "voided" ? "已作废" : "作废"}
                                    </Button>
                                  ),
                                },
                              ]
                            : []),
                        ]}
                      />
                      {(scoresData?.total || 0) > 20 ? (
                        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 12 }}>
                          <Pagination
                            current={scorePage}
                            pageSize={20}
                            total={scoresData.total}
                            showSizeChanger={false}
                            onChange={setScorePage}
                          />
                        </div>
                      ) : null}
                    </Card>

                    <Card size="small" title="成绩审计流水">
                      <Table
                        size="small"
                        rowKey="id"
                        pagination={false}
                        scroll={{ x: "max-content" }}
                        dataSource={logsData?.items || []}
                        columns={[
                          { title: "流水 ID", dataIndex: "id", width: 75 },
                          {
                            title: "动作",
                            dataIndex: "action",
                            render: (v: string) => {
                              const meta = SCORE_LOG_ACTION_META[v];
                              return <Tag color={meta?.color || "default"}>{meta?.label || v}</Tag>;
                            },
                          },
                          { title: "选手", dataIndex: "participant_id" },
                          { title: "游戏 / 课题", render: (_, r: any) => `${r.game_id} / ${r.task_id}` },
                          {
                            title: "新总分",
                            render: (_, r: any) =>
                              r.computed_snapshot?.total_points ??
                              r.after_payload?.total_points ??
                              "—",
                          },
                          {
                            title: "操作人",
                            dataIndex: "operator_id",
                            render: (v: string) => (
                              <Text className="dr-mono" style={{ wordBreak: "break-all" }}>
                                {v || "—"}
                              </Text>
                            ),
                          },
                          { title: "原因", dataIndex: "reason", render: (v) => v || "—" },
                        ]}
                      />
                      {logPage > 1 || logsData?.has_more ? (
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "flex-end",
                            alignItems: "center",
                            gap: 8,
                            marginTop: 12,
                          }}
                        >
                          <Button
                            size="small"
                            disabled={logPage <= 1}
                            onClick={() => setLogPage((p) => Math.max(1, p - 1))}
                          >
                            上一页
                          </Button>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            第 {logPage} 页
                          </Text>
                          <Button
                            size="small"
                            disabled={!logsData?.has_more}
                            onClick={() => setLogPage((p) => p + 1)}
                          >
                            下一页
                          </Button>
                        </div>
                      ) : null}
                    </Card>
                  </Space>
                ),
              },
                  ]
                : []),
              {
                key: "rankings",
                label: canSync ? "榜单与同步" : "实时榜单",
                children: (
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card
                      size="small"
                      title="实时榜单"
                      extra={
                        <Space>
                          <Select
                            style={{ width: 200, maxWidth: "100%" }}
                            value={rankingId}
                            onChange={setRankingId}
                            options={boards.map((b) => ({
                              value: b.leaderboard_id,
                              label: b.title || b.leaderboard_id,
                            }))}
                          />
                          <Button icon={<ReloadOutlined />} onClick={() => loadRanking(true)}>
                            刷新榜单
                          </Button>
                        </Space>
                      }
                    >
                      <Table<any>
                        size="small"
                        pagination={false}
                        scroll={{ x: "max-content" }}
                        rowKey={(r, i) => `${r.participant_id || r.team_id || i}`}
                        dataSource={rankingData?.rows || []}
                        columns={[
                          {
                            title: "名次",
                            dataIndex: "rank",
                            width: 72,
                            render: (v, r) => (r.is_complete === false || !v ? "—" : v),
                          },
                          {
                            title: "选手 / 队伍",
                            dataIndex: "display_name",
                            render: (v, r) => (
                              <Space size={6}>
                                <span>{v}</span>
                                {r.is_complete === false ? (
                                  <Tag color="warning">未完赛</Tag>
                                ) : null}
                              </Space>
                            ),
                          },
                          { title: "总分", dataIndex: "total_points" },
                          { title: "曲数", dataIndex: "task_count" },
                          {
                            title: "晋级线",
                            dataIndex: "above_cutoff",
                            render: (v, r) =>
                              r.is_complete === false ? (
                                <Tag color="default">暂不可晋级</Tag>
                              ) : v ? (
                                <Tag color="success">晋级区内</Tag>
                              ) : (
                                "—"
                              ),
                          },
                        ]}
                      />
                    </Card>

                    {canSync ? (
                      <Card
                        size="small"
                        title={
                          <Space>
                            <SyncOutlined />
                            <span>外置自动拉分同步</span>
                          </Space>
                        }
                      >
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Space wrap>
                          <Select
                            style={{ width: 180, maxWidth: "100%" }}
                            value={syncStage}
                            onChange={setSyncStage}
                            options={stages.map((s) => ({
                              value: s.stage_id,
                              label: s.name || s.stage_id,
                            }))}
                          />
                          <Input
                            style={{ width: 240, maxWidth: "100%" }}
                            placeholder="指定游戏 ID（逗号分隔，留空全部）"
                            value={syncGames}
                            onChange={(e) => setSyncGames(e.target.value)}
                          />
                          <Button
                            onClick={async () => {
                              try {
                                const res = await tourApi("sync-preview", {
                                  id: detail.id,
                                  stage_id: syncStage,
                                  game_ids: splitList(syncGames).length
                                    ? splitList(syncGames)
                                    : undefined,
                                });
                                setSyncSummary(res);
                              } catch (err: any) {
                                message.error(err.message);
                              }
                            }}
                          >
                            Dry-run 预览
                          </Button>
                          <Popconfirm
                            title="确认执行外置同步？"
                            onConfirm={async () => {
                              try {
                                const res = await tourApi("sync-apply", {
                                  id: detail.id,
                                  stage_id: syncStage,
                                  game_ids: splitList(syncGames).length
                                    ? splitList(syncGames)
                                    : undefined,
                                });
                                setSyncSummary(res);
                                message.success("同步已完成");
                                loadRanking();
                              } catch (err: any) {
                                message.error(err.message);
                              }
                            }}
                          >
                            <Button type="primary">执行同步</Button>
                          </Popconfirm>
                        </Space>
                        {syncSummary ? (
                          <pre className="dr-pre">{JSON.stringify(syncSummary, null, 2)}</pre>
                        ) : null}
                      </Space>
                    </Card>
                    ) : null}
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      )}

      <Drawer
        title="新建赛事"
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        width={920}
        styles={{ wrapper: { maxWidth: "100vw" } }}
        extra={
          <Button
            type="primary"
            loading={creating}
            onClick={() => createForm.submit()}
          >
            创建赛事
          </Button>
        }
      >
        <Form
          form={createForm}
          layout="vertical"
          initialValues={{
            visibility_mode: "public",
            timezone: detail?.timezone || "Asia/Shanghai",
            allowed_group_ids: [],
          }}
          onFinish={handleCreateSubmit}
        >
          <Row gutter={12}>
            <Col xs={24} sm={12}>
              <Form.Item
                label="短码 (slug)"
                name="slug"
                rules={[
                  { required: true, message: "请输入短码" },
                  { whitespace: true, message: "短码不能为空" },
                ]}
              >
                <Input placeholder="例如 spring-cup-2026" />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                label="赛事名称"
                name="name"
                rules={[
                  { required: true, message: "请输入名称" },
                  { whitespace: true, message: "赛事名称不能为空" },
                ]}
              >
                <Input placeholder="例如 2026 春季音游杯" />
              </Form.Item>
            </Col>
            <Col xs={24} sm={8}>
              <Form.Item label="可见性" name="visibility_mode">
                <Select options={VISIBILITY_OPTIONS} />
              </Form.Item>
            </Col>
            <Col xs={24} sm={8}>
              <Form.Item label="时区" name="timezone">
                <Input />
              </Form.Item>
            </Col>
            <Col xs={24}>
              <Form.Item
                label="允许群聊（仅「指定群可见」时生效，支持下拉选择或手动输入）"
                name="allowed_group_ids"
              >
                <Select
                  mode="tags"
                  allowClear
                  showSearch
                  optionFilterProp="searchText"
                  placeholder="下拉选择 Bot 已加入的群，或输入群号 / group_openid"
                  options={botGroupOptions}
                  optionRender={renderGroupOption}
                />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item label="简介" name="description">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Divider orientation="left">赛事规则配置</Divider>
          <RuleSchemaEditor
            key={createEditorKey}
            schema={rulesSchema}
            schemaLoading={schemaLoading}
            schemaError={schemaError}
            value={createRuleSpec}
            onChange={setCreateRuleSpec}
            onJsonErrorChange={setCreateRuleJsonError}
            onValidationChange={setCreateRuleErrors}
            template={TEMPLATE_8_PICK_3}
            providers={listData?.providers || []}
            catalogGames={catalogGames}
            onSearchCatalog={handleSearchCatalog}
          />
        </Form>
      </Drawer>

      <Modal
        title={voidModal ? `作废成绩记录 #${voidModal.id}` : "作废成绩"}
        open={Boolean(voidModal)}
        onCancel={() => setVoidModal(null)}
        onOk={async () => {
          if (!voidReason.trim()) {
            message.warning("请填写作废原因");
            return;
          }
          try {
            await tourApi("score-void", {
              id: detail.id,
              score_record_id: voidModal.id,
              reason: voidReason.trim(),
            });
            message.success("成绩已作废");
            setVoidModal(null);
            loadScoresAndLogs();
          } catch (err: any) {
            message.error(err.message);
          }
        }}
      >
        <Input.TextArea
          rows={3}
          value={voidReason}
          onChange={(e) => setVoidReason(e.target.value)}
          placeholder="请输入作废原因"
        />
      </Modal>
    </Space>
  );
};
