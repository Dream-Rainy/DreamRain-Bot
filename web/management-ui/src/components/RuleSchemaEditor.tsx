import React, { useEffect, useMemo, useState } from "react";
import {
  Alert,
  AutoComplete,
  Button,
  Card,
  Checkbox,
  Col,
  Divider,
  Dropdown,
  Empty,
  Image,
  Input,
  InputNumber,
  Modal,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Steps,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  AppstoreAddOutlined,
  CalculatorOutlined,
  CodeOutlined,
  CopyOutlined,
  DeleteOutlined,
  FormOutlined,
  InfoCircleOutlined,
  PlusOutlined,
  SearchOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { safeImageUrl } from "../api/client";
import { RuleValidationIssue, validateRuleSpec } from "../utils/ruleValidation";
import {
  AGGREGATION_MODE_OPTIONS,
  CHUNITHM_RANGE_RULES,
  COMPLETION_REQUIREMENT_OPTIONS,
  COMPONENT_KIND_OPTIONS,
  FIELD_TYPE_OPTIONS,
  FORMULA_EXAMPLES,
  LEADERBOARD_SUBJECT_OPTIONS,
  MAIMAI_RANGE_RULES,
  PARTICIPATION_MODE_OPTIONS,
  QUOTA_MODE_OPTIONS,
  QUOTA_SCOPE_OPTIONS,
  RULE_TEMPLATES,
  SORT_ORDER_OPTIONS,
  STAGE_STATUS_OPTIONS,
  TEAM_AGGREGATION_OPTIONS,
  TEAM_FORMULA_EXAMPLES,
  TEAM_FORMULA_VARS,
  makeGamePreset,
} from "../utils/tournamentI18n";

const { Text } = Typography;

function clone<T>(value: T): T {
  return value === undefined ? value : JSON.parse(JSON.stringify(value));
}

function parseRuleJson(
  text: string,
): { ok: true; value: Record<string, any> } | { ok: false; error: string } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, error: "JSON 语法尚未完整或有误" };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, error: "规则 JSON 顶层必须是对象（{ ... }）" };
  }
  return { ok: true, value: parsed as Record<string, any> };
}

function normalizeSpec(raw: any) {
  const base = raw && typeof raw === "object" ? clone(raw) : {};
  const games = Array.isArray(base.games)
    ? base.games.map((g: any) => ({
        weight: 1,
        ...g,
        input_fields: Array.isArray(g?.input_fields) ? g.input_fields : [],
        scoring: {
          components: Array.isArray(g?.scoring?.components) ? g.scoring.components : [],
          total_formula: g?.scoring?.total_formula ?? null,
          tie_metrics:
            g?.scoring?.tie_metrics && typeof g.scoring.tie_metrics === "object"
              ? g.scoring.tie_metrics
              : {},
        },
      }))
    : [];
  const stages = Array.isArray(base.stages)
    ? base.stages.map((s: any, idx: number) => ({
        order: idx + 1,
        status: "pending",
        start_time: null,
        end_time: null,
        ...s,
        game_selection: {
          min_games: 1,
          max_games: 1,
          allow_change_after_submit: false,
          duplicate_games_allowed: false,
          ...(s?.game_selection || {}),
        },
        submission_policy: {
          quota_mode: "unlimited",
          quota_scope: "participant_total",
          max_count: null,
          require_higher_score: false,
          ...(s?.submission_policy || {}),
        },
        task_aggregation: {
          mode: "sum",
          top_n: null,
          ...(s?.task_aggregation || {}),
        },
        game_aggregation: {
          mode: "sum",
          top_n: null,
          ...(s?.game_aggregation || {}),
        },
        track_pools:
          s?.track_pools && typeof s.track_pools === "object" ? s.track_pools : {},
        sync_policies:
          s?.sync_policies && typeof s.sync_policies === "object" ? s.sync_policies : {},
      }))
    : [];
  return {
    schema_version: 1 as const,
    participation: {
      mode: "individual",
      team_min_size: 1,
      team_max_size: 4,
      self_register: true,
      self_team_manage: true,
      ...(base.participation || {}),
    },
    games,
    tracks:
      Array.isArray(base.tracks) && base.tracks.length
        ? base.tracks
        : [{ track_id: "default", name: "默认赛道", allowed_game_ids: null }],
    stages,
    leaderboards: Array.isArray(base.leaderboards) ? base.leaderboards : [],
  };
}

function nextUniqueKey(existing: Record<string, any>, prefix: string, preferred?: string): string {
  if (preferred && !(preferred in existing)) return preferred;
  let n = 1;
  while (`${prefix}_${n}` in existing) n += 1;
  return `${prefix}_${n}`;
}

const BlurCommitInput: React.FC<{
  value: string;
  onCommit: (next: string) => boolean | void;
  size?: "small" | "middle" | "large";
  status?: "error" | "warning";
  placeholder?: string;
  style?: React.CSSProperties;
  className?: string;
}> = ({ value, onCommit, size, status, placeholder, style, className }) => {
  const [draft, setDraft] = useState(value);
  useEffect(() => {
    setDraft(value);
  }, [value]);
  const flush = () => {
    if (draft === value) return;
    const ok = onCommit(draft);
    if (ok === false) setDraft(value);
  };
  return (
    <Input
      size={size}
      status={status}
      placeholder={placeholder}
      style={style}
      className={className}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={flush}
      onPressEnter={(e) => {
        flush();
        (e.currentTarget as HTMLInputElement).blur();
      }}
    />
  );
};

const FieldLabel: React.FC<{ title: string; tip?: string }> = ({ title, tip }) => (
  <Space size={4} style={{ marginBottom: 4 }}>
    <Text type="secondary" style={{ fontSize: 12 }}>
      {title}
    </Text>
    {tip ? (
      <Tooltip title={tip}>
        <InfoCircleOutlined style={{ fontSize: 12, color: "#8c9bb3", cursor: "help" }} />
      </Tooltip>
    ) : null}
  </Space>
);

const InlineError: React.FC<{ msg?: string }> = ({ msg }) =>
  msg ? (
    <div style={{ color: "#ff4d4f", fontSize: 11, marginTop: 2, lineHeight: 1.35 }}>
      {msg}
    </div>
  ) : null;

export interface CatalogGameOption {
  game_code: string;
  label: string;
}

export interface CatalogChartOption {
  chart_type: string;
  level_index: number;
  difficulty: string;
  level: string;
  internal_level?: number | null;
  note_designer?: string | null;
  label: string;
  chart_ref: {
    game_code: string;
    song_id: string;
    chart_type: string | null;
    level_index: number | null;
  };
}

export interface CatalogSongItem {
  game_code: string;
  game_label?: string;
  song_id: string;
  title: string;
  artist?: string;
  jacket_url?: string | null;
  lookup_command?: string;
  charts: CatalogChartOption[];
}

export interface RuleSchemaEditorProps {
  schema?: any;
  schemaLoading?: boolean;
  schemaError?: string;
  value: any;
  onChange: (next: any) => void;
  onJsonErrorChange?: (error: string) => void;
  onValidationChange?: (errors: RuleValidationIssue[]) => void;
  template?: any;
  providers?: { provider_id: string; display_name?: string }[];
  catalogGames?: CatalogGameOption[];
  onSearchCatalog?: (
    query: string,
    gameCode?: string,
  ) => Promise<{ items: CatalogSongItem[]; total: number }>;
}

export const RuleSchemaEditor: React.FC<RuleSchemaEditorProps> = ({
  value,
  onChange,
  onJsonErrorChange,
  onValidationChange,
  template,
  providers = [],
  catalogGames = [],
  onSearchCatalog,
}) => {
  const [mode, setMode] = useState<"guided" | "json">("guided");
  const [step, setStep] = useState<number>(0);
  const [selectedGameIdx, setSelectedGameIdx] = useState<number>(0);
  const [selectedStageIdx, setSelectedStageIdx] = useState<number>(0);
  const [poolTrackId, setPoolTrackId] = useState<string>("");
  const [poolGameId, setPoolGameId] = useState<string>("");
  const [jsonText, setJsonText] = useState<string>(() => JSON.stringify(value ?? {}, null, 2));
  const [jsonError, setJsonError] = useState<string>("");

  // Arcade-helper catalog song picker modal
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerTargetIdx, setPickerTargetIdx] = useState<number | null>(null);
  const [pickerGameCode, setPickerGameCode] = useState<string | undefined>(undefined);
  const [pickerQuery, setPickerQuery] = useState("");
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerError, setPickerError] = useState("");
  const [pickerItems, setPickerItems] = useState<CatalogSongItem[]>([]);
  const [pickerAddedCount, setPickerAddedCount] = useState(0);

  const spec = useMemo(() => normalizeSpec(value), [value]);
  const games: any[] = spec.games;
  const tracks: any[] = spec.tracks;
  const stages: any[] = spec.stages;
  const leaderboards: any[] = spec.leaderboards;

  const validationIssues = useMemo(
    () => validateRuleSpec(value && typeof value === "object" ? value : spec),
    [value, spec],
  );
  const ruleErrors = useMemo(
    () => validationIssues.filter((item) => item.severity === "error"),
    [validationIssues],
  );
  const ruleWarnings = useMemo(
    () => validationIssues.filter((item) => item.severity === "warning"),
    [validationIssues],
  );
  const errorMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const issue of ruleErrors) {
      if (!map.has(issue.path)) map.set(issue.path, issue.message);
    }
    return map;
  }, [ruleErrors]);
  const errorFor = (path: string) => errorMap.get(path);
  const errorsUnder = (prefix: string) =>
    ruleErrors.filter((issue) => issue.path === prefix || issue.path.startsWith(prefix));
  const stepErrorCount = (targetStep: 0 | 1 | 2 | 3) =>
    ruleErrors.filter((issue) => issue.step === targetStep).length;

  const jumpToIssue = (issue: RuleValidationIssue) => {
    if (mode !== "guided" && !jsonError) {
      setMode("guided");
    }
    setStep(issue.step);
    if (issue.gameIdx !== undefined) setSelectedGameIdx(issue.gameIdx);
    if (issue.stageIdx !== undefined) setSelectedStageIdx(issue.stageIdx);
    if (issue.trackId) setPoolTrackId(issue.trackId);
    if (issue.poolGameId) setPoolGameId(issue.poolGameId);
  };

  const safeGameIdx = games.length ? Math.min(selectedGameIdx, games.length - 1) : 0;
  const activeGame = games[safeGameIdx] || null;
  const safeStageIdx = stages.length ? Math.min(selectedStageIdx, stages.length - 1) : 0;
  const activeStage = stages[safeStageIdx] || null;

  useEffect(() => {
    if (mode === "guided") {
      setJsonText(JSON.stringify(value ?? {}, null, 2));
      setJsonError("");
    }
  }, [value, mode]);

  useEffect(() => {
    onJsonErrorChange?.(jsonError);
  }, [jsonError, onJsonErrorChange]);

  useEffect(() => {
    onValidationChange?.(ruleErrors);
  }, [ruleErrors, onValidationChange]);

  useEffect(() => {
    if (tracks.length && !tracks.some((t) => t.track_id === poolTrackId)) {
      setPoolTrackId(tracks[0].track_id);
    }
  }, [tracks, poolTrackId]);

  useEffect(() => {
    if (games.length && !games.some((g) => g.game_id === poolGameId)) {
      setPoolGameId(games[0].game_id);
    }
  }, [games, poolGameId]);

  const commit = (updater: (draft: ReturnType<typeof normalizeSpec>) => void) => {
    const draft = normalizeSpec(value);
    updater(draft);
    onChange(draft);
  };

  const renameGameId = (
    draft: ReturnType<typeof normalizeSpec>,
    idx: number,
    rawNextId: string,
  ): boolean => {
    const target = draft.games[idx];
    const nextId = rawNextId.trim();
    if (!target || !nextId) return false;
    const oldId = target.game_id;
    if (oldId === nextId) return true;
    if (draft.games.some((g: any, i: number) => i !== idx && g.game_id === nextId)) {
      return false;
    }
    const oldShared = draft.games.some((g: any, i: number) => i !== idx && g.game_id === oldId);
    target.game_id = nextId;
    if (oldShared) return true;
    for (const track of draft.tracks) {
      if (Array.isArray(track.allowed_game_ids)) {
        track.allowed_game_ids = track.allowed_game_ids.map((id: string) =>
          id === oldId ? nextId : id,
        );
      }
    }
    for (const stage of draft.stages) {
      if (stage.track_pools && typeof stage.track_pools === "object") {
        for (const gamePools of Object.values(stage.track_pools) as any[]) {
          if (gamePools && typeof gamePools === "object" && oldId in gamePools && !(nextId in gamePools)) {
            gamePools[nextId] = gamePools[oldId];
            delete gamePools[oldId];
          }
        }
      }
      if (stage.sync_policies && typeof stage.sync_policies === "object" && oldId in stage.sync_policies && !(nextId in stage.sync_policies)) {
        stage.sync_policies[nextId] = stage.sync_policies[oldId];
        delete stage.sync_policies[oldId];
      }
    }
    if (poolGameId === oldId) setPoolGameId(nextId);
    return true;
  };

  const removeGameAt = (draft: ReturnType<typeof normalizeSpec>, idx: number) => {
    const removedId = draft.games[idx]?.game_id;
    draft.games.splice(idx, 1);
    if (removedId === undefined) return;
    for (const track of draft.tracks) {
      if (Array.isArray(track.allowed_game_ids)) {
        const nextAllowed = track.allowed_game_ids.filter((id: string) => id !== removedId);
        track.allowed_game_ids = nextAllowed.length ? nextAllowed : null;
      }
    }
    for (const stage of draft.stages) {
      if (stage.track_pools && typeof stage.track_pools === "object") {
        for (const gamePools of Object.values(stage.track_pools) as any[]) {
          if (gamePools && typeof gamePools === "object") {
            delete gamePools[removedId];
          }
        }
      }
      if (stage.sync_policies && typeof stage.sync_policies === "object") {
        delete stage.sync_policies[removedId];
      }
      if (stage.game_selection && draft.games.length > 0 && !stage.game_selection.duplicate_games_allowed) {
        stage.game_selection.max_games = Math.min(
          Math.max(1, Number(stage.game_selection.max_games || 1)),
          draft.games.length,
        );
        stage.game_selection.min_games = Math.min(
          Math.max(1, Number(stage.game_selection.min_games || 1)),
          stage.game_selection.max_games,
        );
      }
    }
  };

  const renameTrackId = (
    draft: ReturnType<typeof normalizeSpec>,
    idx: number,
    rawNextId: string,
  ): boolean => {
    const target = draft.tracks[idx];
    const nextId = rawNextId.trim();
    if (!target || !nextId) return false;
    const oldId = target.track_id;
    if (oldId === nextId) return true;
    if (draft.tracks.some((t: any, i: number) => i !== idx && t.track_id === nextId)) {
      return false;
    }
    const oldShared = draft.tracks.some((t: any, i: number) => i !== idx && t.track_id === oldId);
    target.track_id = nextId;
    if (oldShared) return true;
    for (const stage of draft.stages) {
      if (stage.track_pools && typeof stage.track_pools === "object" && oldId in stage.track_pools && !(nextId in stage.track_pools)) {
        stage.track_pools[nextId] = stage.track_pools[oldId];
        delete stage.track_pools[oldId];
      }
    }
    for (const lb of draft.leaderboards) {
      if (lb.track_id === oldId) lb.track_id = nextId;
    }
    if (poolTrackId === oldId) setPoolTrackId(nextId);
    return true;
  };

  const removeTrackAt = (draft: ReturnType<typeof normalizeSpec>, idx: number) => {
    const removedId = draft.tracks[idx]?.track_id;
    draft.tracks.splice(idx, 1);
    if (removedId === undefined) return;
    for (const stage of draft.stages) {
      if (stage.track_pools && typeof stage.track_pools === "object") {
        delete stage.track_pools[removedId];
      }
    }
    for (const lb of draft.leaderboards) {
      if (lb.track_id === removedId) lb.track_id = null;
    }
  };

  const renameStageId = (
    draft: ReturnType<typeof normalizeSpec>,
    idx: number,
    rawNextId: string,
  ): boolean => {
    const target = draft.stages[idx];
    const nextId = rawNextId.trim();
    if (!target || !nextId) return false;
    const oldId = target.stage_id;
    if (oldId === nextId) return true;
    if (draft.stages.some((s: any, i: number) => i !== idx && s.stage_id === nextId)) {
      return false;
    }
    const oldShared = draft.stages.some((s: any, i: number) => i !== idx && s.stage_id === oldId);
    target.stage_id = nextId;
    if (oldShared) return true;
    for (const lb of draft.leaderboards) {
      if (Array.isArray(lb.stage_ids)) {
        lb.stage_ids = lb.stage_ids.map((id: string) => (id === oldId ? nextId : id));
      }
    }
    return true;
  };

  const removeStageAt = (draft: ReturnType<typeof normalizeSpec>, idx: number) => {
    const removedId = draft.stages[idx]?.stage_id;
    draft.stages.splice(idx, 1);
    if (removedId === undefined) return;
    for (const lb of draft.leaderboards) {
      if (Array.isArray(lb.stage_ids)) {
        lb.stage_ids = lb.stage_ids.filter((id: string) => id !== removedId);
      }
    }
  };

  const applyTemplateSpec = (nextSpec: any) => {
    const cloned = clone(nextSpec);
    onChange(cloned);
    setJsonText(JSON.stringify(cloned, null, 2));
    setJsonError("");
    setSelectedGameIdx(0);
    setSelectedStageIdx(0);
  };

  const handleModeSwitch = (nextMode: "guided" | "json") => {
    if (nextMode === "json") {
      setJsonText(JSON.stringify(spec, null, 2));
      setJsonError("");
      setMode("json");
      return;
    }
    const parsed = parseRuleJson(jsonText);
    if (!parsed.ok) {
      setJsonError(`${parsed.error}，请修正后再切换到可视化向导。`);
      return;
    }
    setJsonError("");
    onChange(parsed.value);
    setMode("guided");
  };

  // Helper: variables available in formula for a given game & optional component index
  const numericFieldKeys = (game: any): { key: string; label: string }[] =>
    (game?.input_fields || [])
      .filter((f: any) => ["number", "integer", "boolean"].includes(f.field_type) && f.key)
      .map((f: any) => ({ key: f.key, label: f.label || f.key }));

  const componentVarsBefore = (game: any, beforeIdx?: number): { key: string; label: string }[] => {
    const list: any[] = game?.scoring?.components || [];
    const slice = beforeIdx === undefined ? list : list.slice(0, beforeIdx);
    return slice
      .filter((c) => c.key)
      .map((c) => ({ key: c.key, label: c.label || c.key }));
  };

  // All tie_metric keys across games for leaderboard sort_keys dropdown
  const allTieMetricOptions = Array.from(
    new Set(
      games.flatMap((g) => Object.keys(g?.scoring?.tie_metrics || {})),
    ),
  ).map((key) => ({
    value: `tie_sum.${key}`,
    label: `破平指标之和：${key} (tie_sum.${key})`,
  }));

  const sortFieldOptions = [
    { value: "total_points", label: "总分 (total_points)" },
    { value: "task_count", label: "完成课题曲数 (task_count)" },
    { value: "last_achieved_at", label: "最后达成时间 (last_achieved_at)" },
    ...allTieMetricOptions,
  ];

  const renderStepParticipation = () => (
    <Card size="small" title="步骤 1：参赛方式与报名规则">
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Alert
          type="info"
          showIcon
          message="这里决定选手以个人还是组队方式参加比赛，以及是否允许玩家直接在 QQ 群用 /tour join 自主报名。"
        />
        <Row gutter={[16, 16]}>
          <Col xs={24} md={12}>
            <FieldLabel
              title="参赛模式"
              tip="个人赛只计算个人成绩；团队赛要求选手组队；混合赛可同时开设个人榜和团队榜"
            />
            <Select
              style={{ width: "100%" }}
              value={spec.participation.mode}
              onChange={(v) => commit((d) => { d.participation.mode = v; })}
              options={PARTICIPATION_MODE_OPTIONS.map((opt) => ({
                value: opt.value,
                label: opt.label,
                description: opt.description,
              }))}
              optionRender={(option) => (
                <div style={{ padding: "2px 0" }}>
                  <Text strong>{option.data.label}</Text>
                  <div>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      {option.data.description}
                    </Text>
                  </div>
                </div>
              )}
            />
          </Col>
          <Col xs={12} md={6}>
            <FieldLabel title="队伍最少人数" tip="团队赛/混合赛时每支队伍至少需要的成员数" />
            <InputNumber
              style={{ width: "100%" }}
              min={1}
              precision={0}
              status={errorFor("participation.team_min_size") ? "error" : undefined}
              value={spec.participation.team_min_size}
              onChange={(v) =>
                commit((d) => {
                  d.participation.team_min_size = Math.max(1, Number(v || 1));
                })
              }
            />
            <InlineError msg={errorFor("participation.team_min_size")} />
          </Col>
          <Col xs={12} md={6}>
            <FieldLabel title="队伍最多人数" tip="每支队伍允许加入的最大成员数" />
            <InputNumber
              style={{ width: "100%" }}
              min={1}
              precision={0}
              status={errorFor("participation.team_max_size") ? "error" : undefined}
              value={spec.participation.team_max_size}
              onChange={(v) =>
                commit((d) => {
                  d.participation.team_max_size = Math.max(
                    d.participation.team_min_size,
                    Number(v || 1),
                  );
                })
              }
            />
            <InlineError msg={errorFor("participation.team_max_size")} />
          </Col>
          <Col xs={24} sm={12}>
            <Space>
              <Switch
                checked={Boolean(spec.participation.self_register)}
                onChange={(checked) =>
                  commit((d) => {
                    d.participation.self_register = checked;
                  })
                }
              />
              <div>
                <Text strong>允许选手自助报名</Text>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    开启后选手可在 QQ 使用 /tour join 报名；关闭则仅管理员手动录入
                  </Text>
                </div>
              </div>
            </Space>
          </Col>
          <Col xs={24} sm={12}>
            <Space>
              <Switch
                checked={Boolean(spec.participation.self_team_manage)}
                onChange={(checked) =>
                  commit((d) => {
                    d.participation.self_team_manage = checked;
                  })
                }
              />
              <div>
                <Text strong>允许选手自助建队 / 加退队</Text>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    开启后选手可通过 /tour team 自行创建或加入队伍
                  </Text>
                </div>
              </div>
            </Space>
          </Col>
        </Row>
      </Space>
    </Card>
  );

  const renderStepGames = () => {
    const updateActiveGame = (fn: (game: any) => void) => {
      commit((d) => {
        if (d.games[safeGameIdx]) fn(d.games[safeGameIdx]);
      });
    };

    const addGame = (preset: "maimai" | "chunithm" | "generic") => {
      commit((d) => {
        const nextIdx = d.games.length + 1;
        const g = makeGamePreset(preset, nextIdx);
        const existing = new Set(d.games.map((x: any) => x.game_id));
        let suffix = nextIdx;
        while (existing.has(g.game_id)) {
          suffix += 1;
          g.game_id = `${preset === "generic" ? "g" : preset + "_"}${suffix}`;
        }
        d.games.push(g);
        setSelectedGameIdx(d.games.length - 1);
      });
    };

    const inputFields: any[] = activeGame?.input_fields || [];
    const components: any[] = activeGame?.scoring?.components || [];
    const totalVars = [...numericFieldKeys(activeGame), ...componentVarsBefore(activeGame)];
    const tieEntries = Object.entries<string>(activeGame?.scoring?.tie_metrics || {});

    return (
      <Space direction="vertical" size={14} style={{ width: "100%" }}>
        <Alert
          type="info"
          showIcon
          message="配置顺序：① 定义录分时要填的「录入字段」（如难度、分数） → ② 配置如何把字段换算成「计分项」 → ③ 可选自定义「总分公式」与「破平指标」。下方已自动联动，无需手敲键名。"
        />

        <Card
          size="small"
          title={`游戏列表（共 ${games.length} 款）`}
          extra={
            <Space wrap>
              <Dropdown
                menu={{
                  items: [
                    { key: "maimai", label: "添加：舞萌 DX（达成率直算）", onClick: () => addGame("maimai") },
                    { key: "chunithm", label: "添加：中二节奏（分数分段底分）", onClick: () => addGame("chunithm") },
                    { key: "generic", label: "添加：通用音游（难度+分数双底分）", onClick: () => addGame("generic") },
                  ],
                }}
              >
                <Button type="primary" icon={<PlusOutlined />}>
                  新增游戏
                </Button>
              </Dropdown>
              {activeGame ? (
                <Button
                  icon={<CopyOutlined />}
                  onClick={() =>
                    commit((d) => {
                      const copy = clone(d.games[safeGameIdx]);
                      const used = new Set(d.games.map((x: any) => x.game_id));
                      let n = d.games.length + 1;
                      let id = `g${n}`;
                      while (used.has(id)) {
                        n += 1;
                        id = `g${n}`;
                      }
                      copy.game_id = id;
                      copy.name = `${copy.name} 副本`;
                      d.games.push(copy);
                      setSelectedGameIdx(d.games.length - 1);
                    })
                  }
                >
                  复制当前游戏
                </Button>
              ) : null}
            </Space>
          }
        >
          {!games.length ? (
            <Empty description="暂无游戏，请点击右上角「新增游戏」" />
          ) : (
            <Space wrap>
              {games.map((g, idx) => {
                const gErrCount = errorsUnder(`games[${idx}]`).length;
                return (
                  <Tag
                    key={`${g.game_id}-${idx}`}
                    color={gErrCount > 0 ? "error" : idx === safeGameIdx ? "blue" : "default"}
                    style={{
                      cursor: "pointer",
                      padding: "4px 10px",
                      fontSize: 13,
                      fontWeight: idx === safeGameIdx ? 600 : undefined,
                    }}
                    closable={games.length > 1}
                    onClick={() => setSelectedGameIdx(idx)}
                    onClose={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      commit((d) => {
                        removeGameAt(d, idx);
                      });
                      setSelectedGameIdx(Math.max(0, idx - 1));
                    }}
                  >
                    {g.name || g.game_id || `游戏 #${idx + 1}`} ({g.game_id || "未填ID"})
                    {gErrCount > 0 ? ` · ${gErrCount} 错` : ""}
                  </Tag>
                );
              })}
            </Space>
          )}
        </Card>

        {activeGame ? (
          <Card size="small" title={`正在编辑：${activeGame.name || activeGame.game_id}`}>
            <Space direction="vertical" size={16} style={{ width: "100%" }}>
              <Row gutter={[12, 12]}>
                <Col xs={24} sm={6}>
                  <FieldLabel title="游戏 ID（英文短码）" tip="用于关联曲库与拉分，例如 g1、maimai、chuni" />
                  <BlurCommitInput
                    status={errorFor(`games[${safeGameIdx}].game_id`) ? "error" : undefined}
                    value={activeGame.game_id}
                    onCommit={(nextId) => {
                      let ok = false;
                      commit((d) => {
                        ok = renameGameId(d, safeGameIdx, nextId);
                      });
                      return ok;
                    }}
                  />
                  <InlineError msg={errorFor(`games[${safeGameIdx}].game_id`)} />
                </Col>
                <Col xs={24} sm={6}>
                  <FieldLabel title="游戏显示名称" tip="展示在 QQ 指令、曲库和榜单上的中文名称" />
                  <Input
                    status={errorFor(`games[${safeGameIdx}].name`) ? "error" : undefined}
                    value={activeGame.name}
                    onChange={(e) => updateActiveGame((g) => { g.name = e.target.value; })}
                  />
                  <InlineError msg={errorFor(`games[${safeGameIdx}].name`)} />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel
                    title="曲库 / 自动拉分游戏代号（选填）"
                    tip="关联 arcade-helper 曲库选曲及外置拉分，如 maimai / chunithm / sdvx"
                  />
                  <AutoComplete
                    style={{ width: "100%" }}
                    allowClear
                    placeholder="选择或输入如 maimai / chunithm"
                    value={activeGame.provider_game_code || ""}
                    options={catalogGames.map((g) => ({
                      value: g.game_code,
                      label: g.label,
                    }))}
                    filterOption={(input, opt) =>
                      String(opt?.value || "")
                        .toLowerCase()
                        .includes(input.toLowerCase()) ||
                      String(opt?.label || "")
                        .toLowerCase()
                        .includes(input.toLowerCase())
                    }
                    onChange={(val) =>
                      updateActiveGame((g) => {
                        g.provider_game_code = String(val || "").trim() || null;
                      })
                    }
                  />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="游戏权重" tip="仅在阶段聚合方式为「加权求和」时生效，默认 1.0" />
                  <InputNumber
                    style={{ width: "100%" }}
                    min={0}
                    step={0.1}
                    value={activeGame.weight ?? 1}
                    onChange={(v) => updateActiveGame((g) => { g.weight = Number(v ?? 1); })}
                  />
                </Col>
              </Row>

              <Divider orientation="left" style={{ margin: "4px 0" }}>
                ① 录分输入字段（裁判或自动拉分提交哪些原始数据）
              </Divider>
              <Text type="secondary" style={{ fontSize: 12 }}>
                下拉枚举的「选项」即录分时允许输入的原始值（如 Basic、Adv、Exp、Master；QQ 命令录分不区分大小写）。在输入框中键入选项后按逗号或回车即可添加。
              </Text>

              <Table<any>
                size="small"
                pagination={false}
                scroll={{ x: "max-content" }}
                rowKey={(_, i) => String(i)}
                dataSource={inputFields}
                columns={[
                  {
                    title: "字段键名 (英文字母开头)",
                    width: 170,
                    render: (_, f, idx) => {
                      const err = errorFor(`games[${safeGameIdx}].input_fields[${idx}].key`);
                      return (
                        <div>
                          <Input
                            size="small"
                            status={err ? "error" : undefined}
                            value={f.key}
                            placeholder="如 score"
                            onChange={(e) =>
                              updateActiveGame((g) => {
                                g.input_fields[idx].key = e.target.value;
                              })
                            }
                          />
                          <InlineError msg={err} />
                        </div>
                      );
                    },
                  },
                  {
                    title: "中文显示名",
                    width: 150,
                    render: (_, f, idx) => {
                      const err = errorFor(`games[${safeGameIdx}].input_fields[${idx}].label`);
                      return (
                        <div>
                          <Input
                            size="small"
                            status={err ? "error" : undefined}
                            value={f.label}
                            placeholder="如 分数"
                            onChange={(e) =>
                              updateActiveGame((g) => {
                                g.input_fields[idx].label = e.target.value;
                              })
                            }
                          />
                          <InlineError msg={err} />
                        </div>
                      );
                    },
                  },
                  {
                    title: "字段类型",
                    width: 210,
                    render: (_, f, idx) => (
                      <Select
                        size="small"
                        style={{ width: "100%" }}
                        value={f.field_type}
                        onChange={(v) =>
                          updateActiveGame((g) => {
                            const item = g.input_fields[idx];
                            item.field_type = v;
                            if (v === "enum" && !item.options?.length) {
                              item.options = ["1", "2", "3", "4"];
                            }
                            if (v !== "enum") item.options = null;
                          })
                        }
                        options={FIELD_TYPE_OPTIONS}
                      />
                    ),
                  },
                  {
                    title: "选项 / 取值范围",
                    width: 260,
                    render: (_, f, idx) => {
                      const optErr = errorFor(`games[${safeGameIdx}].input_fields[${idx}].options`);
                      const boundErr = errorFor(`games[${safeGameIdx}].input_fields[${idx}].bounds`);
                      return f.field_type === "enum" ? (
                        <div>
                          <Select
                            mode="tags"
                            size="small"
                            status={optErr ? "error" : undefined}
                            style={{ width: "100%", minWidth: 200 }}
                            open={false}
                            suffixIcon={null}
                            tokenSeparators={[",", "，"]}
                            placeholder="输入选项按逗号或回车，如 Basic, Adv, Exp, Master"
                            value={Array.isArray(f.options) ? f.options : []}
                            onChange={(vals: string[]) =>
                              updateActiveGame((g) => {
                                const cleaned = Array.from(
                                  new Set(
                                    (vals || [])
                                      .map((s) => String(s).trim())
                                      .filter(Boolean),
                                  ),
                                );
                                g.input_fields[idx].options = cleaned;
                              })
                            }
                          />
                          <InlineError msg={optErr} />
                        </div>
                      ) : f.field_type === "number" || f.field_type === "integer" ? (
                        <div>
                          <Space size={4}>
                            <InputNumber
                              size="small"
                              status={boundErr ? "error" : undefined}
                              placeholder="最小"
                              style={{ width: 90 }}
                              value={f.min_value}
                              onChange={(v) =>
                                updateActiveGame((g) => {
                                  g.input_fields[idx].min_value = v ?? null;
                                })
                              }
                            />
                            <span>~</span>
                            <InputNumber
                              size="small"
                              status={boundErr ? "error" : undefined}
                              placeholder="最大"
                              style={{ width: 95 }}
                              value={f.max_value}
                              onChange={(v) =>
                                updateActiveGame((g) => {
                                  g.input_fields[idx].max_value = v ?? null;
                                })
                              }
                            />
                          </Space>
                          <InlineError msg={boundErr} />
                        </div>
                      ) : (
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          是 / 否
                        </Text>
                      );
                    },
                  },
                  {
                    title: "必填",
                    width: 60,
                    render: (_, f, idx) => (
                      <Checkbox
                        checked={f.required !== false}
                        onChange={(e) =>
                          updateActiveGame((g) => {
                            g.input_fields[idx].required = e.target.checked;
                          })
                        }
                      />
                    ),
                  },
                  {
                    title: "删",
                    width: 50,
                    render: (_, __, idx) => (
                      <Button
                        size="small"
                        type="text"
                        danger
                        icon={<DeleteOutlined />}
                        disabled={inputFields.length <= 1}
                        onClick={() =>
                          updateActiveGame((g) => {
                            g.input_fields.splice(idx, 1);
                          })
                        }
                      />
                    ),
                  },
                ]}
              />
              <Button
                type="dashed"
                icon={<PlusOutlined />}
                onClick={() =>
                  updateActiveGame((g) => {
                    g.input_fields.push({
                      key: `field_${g.input_fields.length + 1}`,
                      label: `字段 ${g.input_fields.length + 1}`,
                      field_type: "number",
                      required: true,
                      options: null,
                      min_value: 0,
                      max_value: null,
                    });
                  })
                }
              >
                添加录入字段
              </Button>

              <Divider orientation="left" style={{ margin: "4px 0" }}>
                ② 计分项（把上面的录入字段换算成分数）
              </Divider>

              {components.map((comp, cIdx) => {
                const srcField = inputFields.find((f) => f.key === comp.source_field);
                const availVars = [
                  ...numericFieldKeys(activeGame),
                  ...componentVarsBefore(activeGame, cIdx),
                ];
                const compPrefix = `games[${safeGameIdx}].scoring.components[${cIdx}]`;
                const compErrs = errorsUnder(compPrefix);
                return (
                  <Card
                    key={cIdx}
                    size="small"
                    type="inner"
                    title={
                      <Space size={8}>
                        <span>{`计分项 #${cIdx + 1}：${comp.label || comp.key || "未命名"}`}</span>
                        {compErrs.length > 0 ? (
                          <Tag color="error">{compErrs.length} 处错误</Tag>
                        ) : null}
                      </Space>
                    }
                    extra={
                      <Button
                        size="small"
                        type="text"
                        danger
                        icon={<DeleteOutlined />}
                        disabled={components.length <= 1}
                        onClick={() =>
                          updateActiveGame((g) => {
                            g.scoring.components.splice(cIdx, 1);
                          })
                        }
                      >
                        删除
                      </Button>
                    }
                  >
                    <Space direction="vertical" size={12} style={{ width: "100%" }}>
                      <Row gutter={[12, 12]}>
                        <Col xs={12} sm={6}>
                          <FieldLabel title="计分项键名" tip="可供后续公式或总分公式引用，如 diff_pt、score_pt" />
                          <Input
                            status={errorFor(`${compPrefix}.key`) ? "error" : undefined}
                            value={comp.key}
                            onChange={(e) =>
                              updateActiveGame((g) => {
                                g.scoring.components[cIdx].key = e.target.value;
                              })
                            }
                          />
                          <InlineError msg={errorFor(`${compPrefix}.key`)} />
                        </Col>
                        <Col xs={12} sm={6}>
                          <FieldLabel title="中文名称" tip="展示在成绩明细中的名称，如 难度底分" />
                          <Input
                            status={errorFor(`${compPrefix}.label`) ? "error" : undefined}
                            value={comp.label}
                            onChange={(e) =>
                              updateActiveGame((g) => {
                                g.scoring.components[cIdx].label = e.target.value;
                              })
                            }
                          />
                          <InlineError msg={errorFor(`${compPrefix}.label`)} />
                        </Col>
                        <Col xs={24} sm={6}>
                          <FieldLabel title="换算方式" tip="决定如何从录入字段算出该项得分" />
                          <Select
                            style={{ width: "100%" }}
                            value={comp.kind}
                            onChange={(v) =>
                              updateActiveGame((g) => {
                                const c = g.scoring.components[cIdx];
                                c.kind = v;
                                if (v === "lookup") {
                                  const f = g.input_fields.find(
                                    (x: any) => x.field_type === "enum",
                                  );
                                  if (!c.source_field && f) c.source_field = f.key;
                                  if (!c.mapping || !Object.keys(c.mapping).length) {
                                    const opts = f?.options || ["1", "2", "3", "4"];
                                    c.mapping = Object.fromEntries(
                                      opts.map((o: string, i: number) => [o, i + 1]),
                                    );
                                  }
                                } else if (v === "range_table") {
                                  const f = g.input_fields.find((x: any) =>
                                    ["number", "integer"].includes(x.field_type),
                                  );
                                  if (!c.source_field && f) c.source_field = f.key;
                                  if (!c.rules?.length) c.rules = clone(MAIMAI_RANGE_RULES);
                                } else if (v === "linear") {
                                  const f = g.input_fields.find((x: any) =>
                                    ["number", "integer"].includes(x.field_type),
                                  );
                                  if (!c.source_field && f) c.source_field = f.key;
                                } else if (v === "formula") {
                                  c.source_field = null;
                                  if (!c.expression) c.expression = "score";
                                }
                              })
                            }
                            options={COMPONENT_KIND_OPTIONS}
                          />
                        </Col>
                        {comp.kind !== "formula" ? (
                          <Col xs={24} sm={6}>
                            <FieldLabel
                              title="来源录入字段"
                              tip="直接选择步骤①已定义的录入字段，无需手动输入键名"
                            />
                            <Select
                              style={{ width: "100%" }}
                              status={errorFor(`${compPrefix}.source_field`) ? "error" : undefined}
                              placeholder="选择来源字段"
                              value={comp.source_field || undefined}
                              onChange={(v) =>
                                updateActiveGame((g) => {
                                  const c = g.scoring.components[cIdx];
                                  c.source_field = v;
                                  if (c.kind === "lookup") {
                                    const matched = g.input_fields.find((x: any) => x.key === v);
                                    if (matched?.options?.length && !Object.keys(c.mapping || {}).length) {
                                      c.mapping = Object.fromEntries(
                                        matched.options.map((o: string, i: number) => [o, i + 1]),
                                      );
                                    }
                                  }
                                })
                              }
                              options={inputFields.map((f) => ({
                                value: f.key,
                                label: `${f.label || f.key} (${f.key})`,
                              }))}
                            />
                            <InlineError msg={errorFor(`${compPrefix}.source_field`)} />
                          </Col>
                        ) : null}
                      </Row>

                      {comp.kind === "lookup" ? (() => {
                        const mappingKeys = Object.keys(comp.mapping || {});
                        const srcOptions: string[] =
                          srcField?.field_type === "enum" && Array.isArray(srcField.options)
                            ? srcField.options
                            : [];
                        const optionSet = new Set(srcOptions);
                        const mappingKeySet = new Set(mappingKeys);
                        const extraInMapping =
                          srcField?.field_type === "enum"
                            ? mappingKeys.filter((k) => !optionSet.has(k))
                            : [];
                        const missingInMapping =
                          srcField?.field_type === "enum" && comp.default == null
                            ? srcOptions.filter((o) => !mappingKeySet.has(o))
                            : [];
                        const hasMismatch =
                          extraInMapping.length > 0 || missingInMapping.length > 0;
                        return (
                          <Space direction="vertical" size={8} style={{ width: "100%" }}>
                            <Space wrap>
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                按枚举值查表给分（左侧须与上方「录入字段」选项一致，右侧为对应得分 pt）：
                              </Text>
                              {srcOptions.length ? (
                                <Button
                                  size="small"
                                  icon={<ThunderboltOutlined />}
                                  onClick={() =>
                                    updateActiveGame((g) => {
                                      const current = g.scoring.components[cIdx].mapping || {};
                                      g.scoring.components[cIdx].mapping = Object.fromEntries(
                                        srcOptions.map((o: string, i: number) => [
                                          o,
                                          current[o] ?? i + 1,
                                        ]),
                                      );
                                    })
                                  }
                                >
                                  从「{srcField?.label || srcField?.key}」同步选项到此表
                                </Button>
                              ) : null}
                              {srcField?.field_type === "enum" && mappingKeys.length ? (
                                <Button
                                  size="small"
                                  icon={<ThunderboltOutlined />}
                                  onClick={() =>
                                    updateActiveGame((g) => {
                                      const targetField = g.input_fields.find(
                                        (item: any) => item.key === comp.source_field,
                                      );
                                      if (targetField) {
                                        targetField.options = [...mappingKeys];
                                      }
                                    })
                                  }
                                >
                                  将此表选项同步回「{srcField.label || srcField.key}」
                                </Button>
                              ) : null}
                              <Button
                                size="small"
                                type="dashed"
                                icon={<PlusOutlined />}
                                onClick={() =>
                                  updateActiveGame((g) => {
                                    const m = { ...(g.scoring.components[cIdx].mapping || {}) };
                                    m[nextUniqueKey(m, "opt")] = 1;
                                    g.scoring.components[cIdx].mapping = m;
                                  })
                                }
                              >
                                添加选项分值
                              </Button>
                            </Space>
                            {errorFor(`${compPrefix}.mapping`) ? (
                              <Alert type="error" showIcon message={errorFor(`${compPrefix}.mapping`)} />
                            ) : null}
                            {hasMismatch ? (
                              <Alert
                                type="warning"
                                showIcon
                                message="查表选项与上方录入字段的允许选项不一致"
                                description={
                                  <Space direction="vertical" size={4}>
                                    {extraInMapping.length ? (
                                      <span>
                                        查表中存在未在「{srcField?.label || srcField?.key}」声明的选项：
                                        <strong>{extraInMapping.join("、")}</strong>
                                        （直接输入这些值会被录入校验拦截；可点上方「将此表选项同步回录入字段」一键对齐）。
                                      </span>
                                    ) : null}
                                    {missingInMapping.length ? (
                                      <span>
                                        录入字段中的选项 <strong>{missingInMapping.join("、")}</strong>{" "}
                                        尚未配置查表得分（输入这些值会因未命中查表而报错）。
                                      </span>
                                    ) : null}
                                  </Space>
                                }
                              />
                            ) : null}
                            <Row gutter={[8, 8]}>
                              {Object.entries<number>(comp.mapping || {}).map(([k, v], mIdx) => (
                                <Col xs={24} sm={12} md={8} key={mIdx}>
                                  <Space.Compact style={{ width: "100%" }}>
                                    <BlurCommitInput
                                      size="small"
                                      style={{ flex: 1, minWidth: 0 }}
                                      value={k}
                                      placeholder="录入选项值"
                                      onCommit={(rawNext) => {
                                        const nextKey = rawNext.trim();
                                        if (!nextKey) return false;
                                        const currentMap = comp.mapping || {};
                                        if (nextKey !== k && nextKey in currentMap) return false;
                                        updateActiveGame((g) => {
                                          const entries = Object.entries(
                                            g.scoring.components[cIdx].mapping || {},
                                          );
                                          entries[mIdx] = [nextKey, v];
                                          g.scoring.components[cIdx].mapping = Object.fromEntries(entries);
                                        });
                                        return true;
                                      }}
                                    />
                                    <InputNumber
                                      size="small"
                                      style={{ flex: 1, minWidth: 0 }}
                                      value={v}
                                      placeholder="对应得分(pt)"
                                      onChange={(nv) =>
                                        updateActiveGame((g) => {
                                          g.scoring.components[cIdx].mapping = {
                                            ...(g.scoring.components[cIdx].mapping || {}),
                                            [k]: Number(nv ?? 0),
                                          };
                                        })
                                      }
                                    />
                                    <Button
                                      size="small"
                                      danger
                                      style={{ flex: "none" }}
                                      icon={<DeleteOutlined />}
                                      onClick={() =>
                                        updateActiveGame((g) => {
                                          const copy = {
                                            ...(g.scoring.components[cIdx].mapping || {}),
                                          };
                                          delete copy[k];
                                          g.scoring.components[cIdx].mapping = copy;
                                        })
                                      }
                                    />
                                  </Space.Compact>
                                </Col>
                              ))}
                            </Row>
                          </Space>
                        );
                      })() : null}

                      {comp.kind === "range_table" ? (
                        <Space direction="vertical" size={8} style={{ width: "100%" }}>
                          <Space wrap>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              按从上到下顺序命中首个满足条件的档位：
                            </Text>
                            <Button
                              size="small"
                              icon={<ThunderboltOutlined />}
                              onClick={() =>
                                updateActiveGame((g) => {
                                  g.scoring.components[cIdx].rules = clone(MAIMAI_RANGE_RULES);
                                })
                              }
                            >
                              填入舞萌达成率档
                            </Button>
                            <Button
                              size="small"
                              icon={<ThunderboltOutlined />}
                              onClick={() =>
                                updateActiveGame((g) => {
                                  g.scoring.components[cIdx].rules = clone(CHUNITHM_RANGE_RULES);
                                })
                              }
                            >
                              填入中二分数档
                            </Button>
                            <Button
                              size="small"
                              type="dashed"
                              icon={<PlusOutlined />}
                              onClick={() =>
                                updateActiveGame((g) => {
                                  const rules = g.scoring.components[cIdx].rules || [];
                                  rules.push({
                                    min: 0,
                                    min_inclusive: true,
                                    max: null,
                                    max_inclusive: true,
                                    value: 1,
                                  });
                                  g.scoring.components[cIdx].rules = rules;
                                })
                              }
                            >
                              添加档位
                            </Button>
                          </Space>
                          {errorFor(`${compPrefix}.rules`) ? (
                            <Alert type="error" showIcon message={errorFor(`${compPrefix}.rules`)} />
                          ) : null}
                          <Table<any>
                            size="small"
                            pagination={false}
                            scroll={{ x: "max-content" }}
                            rowKey={(_, i) => String(i)}
                            dataSource={comp.rules || []}
                            columns={[
                              {
                                title: "下界 (min)",
                                render: (_, r, rIdx) => (
                                  <Space size={4}>
                                    <Select
                                      size="small"
                                      style={{ width: 64 }}
                                      value={r.min_inclusive !== false}
                                      onChange={(val) =>
                                        updateActiveGame((g) => {
                                          g.scoring.components[cIdx].rules[rIdx].min_inclusive = val;
                                        })
                                      }
                                      options={[
                                        { value: true, label: "≥" },
                                        { value: false, label: ">" },
                                      ]}
                                    />
                                    <InputNumber
                                      size="small"
                                      placeholder="不限"
                                      style={{ width: 110 }}
                                      value={r.min}
                                      onChange={(val) =>
                                        updateActiveGame((g) => {
                                          g.scoring.components[cIdx].rules[rIdx].min = val ?? null;
                                        })
                                      }
                                    />
                                  </Space>
                                ),
                              },
                              {
                                title: "上界 (max，可选)",
                                render: (_, r, rIdx) => {
                                  const rowErr = errorFor(`${compPrefix}.rules[${rIdx}]`);
                                  return (
                                    <div>
                                      <Space size={4}>
                                        <Select
                                          size="small"
                                          style={{ width: 64 }}
                                          value={r.max_inclusive !== false}
                                          onChange={(val) =>
                                            updateActiveGame((g) => {
                                              g.scoring.components[cIdx].rules[rIdx].max_inclusive = val;
                                            })
                                          }
                                          options={[
                                            { value: true, label: "≤" },
                                            { value: false, label: "<" },
                                          ]}
                                        />
                                        <InputNumber
                                          size="small"
                                          status={rowErr ? "error" : undefined}
                                          placeholder="不限"
                                          style={{ width: 110 }}
                                          value={r.max}
                                          onChange={(val) =>
                                            updateActiveGame((g) => {
                                              g.scoring.components[cIdx].rules[rIdx].max = val ?? null;
                                            })
                                          }
                                        />
                                      </Space>
                                      <InlineError msg={rowErr} />
                                    </div>
                                  );
                                },
                              },
                              {
                                title: "对应得分",
                                render: (_, r, rIdx) => (
                                  <InputNumber
                                    size="small"
                                    style={{ width: 100 }}
                                    value={r.value}
                                    onChange={(val) =>
                                      updateActiveGame((g) => {
                                        g.scoring.components[cIdx].rules[rIdx].value = Number(
                                          val ?? 0,
                                        );
                                      })
                                    }
                                  />
                                ),
                              },
                              {
                                title: "删",
                                width: 50,
                                render: (_, __, rIdx) => (
                                  <Button
                                    size="small"
                                    type="text"
                                    danger
                                    icon={<DeleteOutlined />}
                                    onClick={() =>
                                      updateActiveGame((g) => {
                                        g.scoring.components[cIdx].rules.splice(rIdx, 1);
                                      })
                                    }
                                  />
                                ),
                              },
                            ]}
                          />
                        </Space>
                      ) : null}

                      {comp.kind === "linear" ? (
                        <Space direction="vertical" size={8} style={{ width: "100%" }}>
                          <Alert
                            type="info"
                            message={`当前换算算式：得分 = ${comp.source_field || "来源字段"} × ${comp.factor ?? 1} + ${comp.offset ?? 0}`}
                          />
                          <Row gutter={[12, 12]}>
                            <Col xs={12} sm={6}>
                              <FieldLabel title="偏移量 (offset)" />
                              <InputNumber
                                style={{ width: "100%" }}
                                value={comp.offset ?? 0}
                                onChange={(v) =>
                                  updateActiveGame((g) => {
                                    g.scoring.components[cIdx].offset = Number(v ?? 0);
                                  })
                                }
                              />
                            </Col>
                            <Col xs={12} sm={6}>
                              <FieldLabel title="乘数系数 (factor)" />
                              <InputNumber
                                style={{ width: "100%" }}
                                step={0.1}
                                value={comp.factor ?? 1}
                                onChange={(v) =>
                                  updateActiveGame((g) => {
                                    g.scoring.components[cIdx].factor = Number(v ?? 1);
                                  })
                                }
                              />
                            </Col>
                            <Col xs={8} sm={4}>
                              <FieldLabel title="下限截断" />
                              <InputNumber
                                style={{ width: "100%" }}
                                status={errorFor(`${compPrefix}.clamp`) ? "error" : undefined}
                                placeholder="不限"
                                value={comp.clamp_min}
                                onChange={(v) =>
                                  updateActiveGame((g) => {
                                    g.scoring.components[cIdx].clamp_min = v ?? null;
                                  })
                                }
                              />
                            </Col>
                            <Col xs={8} sm={4}>
                              <FieldLabel title="上限截断" />
                              <InputNumber
                                style={{ width: "100%" }}
                                status={errorFor(`${compPrefix}.clamp`) ? "error" : undefined}
                                placeholder="不限"
                                value={comp.clamp_max}
                                onChange={(v) =>
                                  updateActiveGame((g) => {
                                    g.scoring.components[cIdx].clamp_max = v ?? null;
                                  })
                                }
                              />
                              <InlineError msg={errorFor(`${compPrefix}.clamp`)} />
                            </Col>
                            <Col xs={8} sm={4}>
                              <FieldLabel title="保留小数位" />
                              <InputNumber
                                style={{ width: "100%" }}
                                status={errorFor(`${compPrefix}.precision`) ? "error" : undefined}
                                min={0}
                                precision={0}
                                placeholder="不限"
                                value={comp.precision}
                                onChange={(v) =>
                                  updateActiveGame((g) => {
                                    g.scoring.components[cIdx].precision = v ?? null;
                                  })
                                }
                              />
                              <InlineError msg={errorFor(`${compPrefix}.precision`)} />
                            </Col>
                          </Row>
                        </Space>
                      ) : null}

                      {comp.kind === "formula" ? (
                        <Space direction="vertical" size={8} style={{ width: "100%" }}>
                          <FieldLabel
                            title="数学公式表达式"
                            tip="支持 + - * / // % **、比较/三元表达式、min/max/abs/round/floor/ceil"
                          />
                          <Input
                            className="dr-mono"
                            status={errorFor(`${compPrefix}.expression`) ? "error" : undefined}
                            placeholder="例如 round(score * 0.1, 2)"
                            value={comp.expression || ""}
                            onChange={(e) =>
                              updateActiveGame((g) => {
                                g.scoring.components[cIdx].expression = e.target.value;
                              })
                            }
                          />
                          <InlineError msg={errorFor(`${compPrefix}.expression`)} />
                          <Space wrap size={[6, 6]}>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              可用变量（点击插入）：
                            </Text>
                            {availVars.map((v) => (
                              <Tag
                                key={v.key}
                                color="blue"
                                style={{ cursor: "pointer" }}
                                onClick={() =>
                                  updateActiveGame((g) => {
                                    const prev = g.scoring.components[cIdx].expression || "";
                                    g.scoring.components[cIdx].expression = prev
                                      ? `${prev} + ${v.key}`
                                      : v.key;
                                  })
                                }
                              >
                                {v.key}（{v.label}）
                              </Tag>
                            ))}
                          </Space>
                        </Space>
                      ) : null}
                    </Space>
                  </Card>
                );
              })}

              <Button
                type="dashed"
                icon={<PlusOutlined />}
                onClick={() =>
                  updateActiveGame((g) => {
                    const firstNum = g.input_fields.find((x: any) =>
                      ["number", "integer"].includes(x.field_type),
                    );
                    g.scoring.components.push({
                      key: `pt_${g.scoring.components.length + 1}`,
                      label: `计分项 ${g.scoring.components.length + 1}`,
                      kind: "linear",
                      source_field: firstNum?.key || g.input_fields[0]?.key || null,
                      mapping: null,
                      rules: null,
                      default: null,
                      offset: 0,
                      factor: 1,
                      clamp_min: null,
                      clamp_max: null,
                      precision: null,
                      expression: null,
                    });
                  })
                }
              >
                添加计分项
              </Button>

              <Divider orientation="left" style={{ margin: "4px 0" }}>
                ③ 单曲总分公式 & 破平指标
              </Divider>

              <Row gutter={[16, 16]}>
                <Col xs={24} lg={14}>
                  <FieldLabel
                    title="单曲总分公式（留空 = 自动把上方所有计分项直接相加）"
                    tip="需要加权、封顶或条件加分时再填写；支持 + - * /、三元条件及 min/max/abs/round/floor/ceil"
                  />
                  <Input
                    className="dr-mono"
                    status={
                      errorFor(`games[${safeGameIdx}].scoring.total_formula`)
                        ? "error"
                        : undefined
                    }
                    placeholder="留空默认全部计分项求和，例如 diff_pt + score_pt"
                    value={activeGame.scoring?.total_formula || ""}
                    onChange={(e) =>
                      updateActiveGame((g) => {
                        g.scoring.total_formula = e.target.value === "" ? null : e.target.value;
                      })
                    }
                    onBlur={(e) =>
                      updateActiveGame((g) => {
                        g.scoring.total_formula = e.target.value.trim() || null;
                      })
                    }
                  />
                  <InlineError msg={errorFor(`games[${safeGameIdx}].scoring.total_formula`)} />
                  <Space wrap size={[6, 6]} style={{ marginTop: 8 }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      <CalculatorOutlined /> 可用变量：
                    </Text>
                    {totalVars.map((v) => (
                      <Tag
                        key={v.key}
                        color="geekblue"
                        style={{ cursor: "pointer" }}
                        onClick={() =>
                          updateActiveGame((g) => {
                            const prev = g.scoring.total_formula || "";
                            g.scoring.total_formula = prev ? `${prev} + ${v.key}` : v.key;
                          })
                        }
                      >
                        {v.key}（{v.label}）
                      </Tag>
                    ))}
                  </Space>
                  <Space wrap size={[6, 6]} style={{ marginTop: 6 }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      常用公式示例（点击填入）：
                    </Text>
                    {FORMULA_EXAMPLES.map((ex) => (
                      <Tooltip key={ex.expr} title={`${ex.desc}：${ex.expr}`}>
                        <Tag
                          style={{ cursor: "pointer" }}
                          onClick={() =>
                            updateActiveGame((g) => {
                              g.scoring.total_formula = ex.expr;
                            })
                          }
                        >
                          {ex.label}: <code>{ex.expr}</code>
                        </Tag>
                      </Tooltip>
                    ))}
                  </Space>
                </Col>

                <Col xs={24} lg={10}>
                  <FieldLabel
                    title="破平指标（总分相同时用来比大小的指标）"
                    tip="例如总底分都是 18 分时，再比较原始达成率总和（键名填 score，表达式填 score）"
                  />
                  <Space direction="vertical" size={8} style={{ width: "100%" }}>
                    {tieEntries.map(([k, expr], tIdx) => {
                      const tieErr = errorFor(`games[${safeGameIdx}].scoring.tie_metrics.${k}`);
                      return (
                        <div key={tIdx}>
                          <Space.Compact style={{ width: "100%" }}>
                            <BlurCommitInput
                              size="small"
                              style={{ flex: "0 1 40%", minWidth: 0 }}
                              value={k}
                              placeholder="指标名如 score"
                              onCommit={(rawNext) => {
                                const nextKey = rawNext.trim();
                                if (!nextKey) return false;
                                const currentMetrics = activeGame.scoring?.tie_metrics || {};
                                if (nextKey !== k && nextKey in currentMetrics) return false;
                                updateActiveGame((g) => {
                                  const entries = Object.entries(g.scoring.tie_metrics || {});
                                  entries[tIdx] = [nextKey, expr];
                                  g.scoring.tie_metrics = Object.fromEntries(entries);
                                });
                                return true;
                              }}
                            />
                            <Input
                              size="small"
                              status={tieErr ? "error" : undefined}
                              style={{ flex: 1, minWidth: 0 }}
                              className="dr-mono"
                              value={expr}
                              placeholder="公式如 score"
                              onChange={(e) =>
                                updateActiveGame((g) => {
                                  g.scoring.tie_metrics = {
                                    ...(g.scoring.tie_metrics || {}),
                                    [k]: e.target.value,
                                  };
                                })
                              }
                            />
                            <Button
                              size="small"
                              danger
                              style={{ flex: "none" }}
                              icon={<DeleteOutlined />}
                              onClick={() =>
                                updateActiveGame((g) => {
                                  const next = { ...(g.scoring.tie_metrics || {}) };
                                  delete next[k];
                                  g.scoring.tie_metrics = next;
                                })
                              }
                            />
                          </Space.Compact>
                          <InlineError msg={tieErr} />
                        </div>
                      );
                    })}
                    <Button
                      size="small"
                      type="dashed"
                      icon={<PlusOutlined />}
                      onClick={() =>
                        updateActiveGame((g) => {
                          const existing = g.scoring.tie_metrics || {};
                          const defaultExpr = numericFieldKeys(g)[0]?.key || "score";
                          const key = nextUniqueKey(existing, "tie", defaultExpr);
                          g.scoring.tie_metrics = {
                            ...existing,
                            [key]: defaultExpr,
                          };
                        })
                      }
                    >
                      添加破平指标
                    </Button>
                  </Space>
                </Col>
              </Row>
            </Space>
          </Card>
        ) : null}
      </Space>
    );
  };

  const renderStepStages = () => {
    const updateActiveStage = (fn: (stage: any) => void) => {
      commit((d) => {
        if (d.stages[safeStageIdx]) fn(d.stages[safeStageIdx]);
      });
    };

    const activeTasks: any[] =
      activeStage?.track_pools?.[poolTrackId]?.[poolGameId] || [];

    const setPoolTasks = (nextTasks: any[]) => {
      updateActiveStage((s) => {
        if (!s.track_pools) s.track_pools = {};
        if (!s.track_pools[poolTrackId]) s.track_pools[poolTrackId] = {};
        if (nextTasks.length === 0) {
          delete s.track_pools[poolTrackId][poolGameId];
        } else {
          s.track_pools[poolTrackId][poolGameId] = nextTasks;
        }
      });
    };

    return (
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Card
          size="small"
          title="赛道分组（例如 公开组 / 女子组 / 默认赛道）"
          extra={
            <Button
              size="small"
              type="dashed"
              icon={<PlusOutlined />}
              onClick={() =>
                commit((d) => {
                  d.tracks.push({
                    track_id: `track_${d.tracks.length + 1}`,
                    name: `赛道 ${d.tracks.length + 1}`,
                    allowed_game_ids: null,
                  });
                })
              }
            >
              新增赛道
            </Button>
          }
        >
          <Table<any>
            size="small"
            pagination={false}
            scroll={{ x: "max-content" }}
            rowKey={(_, i) => String(i)}
            dataSource={tracks}
            columns={[
              {
                title: "赛道 ID",
                width: 150,
                render: (_, t, idx) => {
                  const err = errorFor(`tracks[${idx}].track_id`);
                  return (
                    <div>
                      <BlurCommitInput
                        size="small"
                        status={err ? "error" : undefined}
                        value={t.track_id}
                        onCommit={(nextId) => {
                          let ok = false;
                          commit((d) => {
                            ok = renameTrackId(d, idx, nextId);
                          });
                          return ok;
                        }}
                      />
                      <InlineError msg={err} />
                    </div>
                  );
                },
              },
              {
                title: "赛道名称",
                width: 180,
                render: (_, t, idx) => {
                  const err = errorFor(`tracks[${idx}].name`);
                  return (
                    <div>
                      <Input
                        size="small"
                        status={err ? "error" : undefined}
                        value={t.name}
                        onChange={(e) =>
                          commit((d) => {
                            d.tracks[idx].name = e.target.value;
                          })
                        }
                      />
                      <InlineError msg={err} />
                    </div>
                  );
                },
              },
              {
                title: "限定游戏（留空表示全部游戏可用）",
                render: (_, t, idx) => {
                  const err = errorFor(`tracks[${idx}].allowed_game_ids`);
                  return (
                    <div>
                      <Select
                        size="small"
                        mode="multiple"
                        allowClear
                        status={err ? "error" : undefined}
                        style={{ width: "100%" }}
                        placeholder="留空 = 全部游戏可用"
                        value={t.allowed_game_ids || []}
                        onChange={(vals: string[]) =>
                          commit((d) => {
                            const trackId = d.tracks[idx]?.track_id;
                            d.tracks[idx].allowed_game_ids = vals.length ? vals : null;
                            if (vals.length && trackId !== undefined) {
                              const allowed = new Set(vals);
                              for (const stage of d.stages) {
                                const pools = stage.track_pools?.[trackId];
                                if (pools && typeof pools === "object") {
                                  for (const gid of Object.keys(pools)) {
                                    if (!allowed.has(gid)) delete pools[gid];
                                  }
                                }
                              }
                            }
                          })
                        }
                        options={games.map((g) => ({
                          value: g.game_id,
                          label: `${g.name || g.game_id} (${g.game_id})`,
                        }))}
                      />
                      <InlineError msg={err} />
                    </div>
                  );
                },
              },
              {
                title: "删",
                width: 50,
                render: (_, __, idx) => (
                  <Button
                    size="small"
                    type="text"
                    danger
                    icon={<DeleteOutlined />}
                    disabled={tracks.length <= 1}
                    onClick={() =>
                      commit((d) => {
                        removeTrackAt(d, idx);
                      })
                    }
                  />
                ),
              },
            ]}
          />
        </Card>

        <Card
          size="small"
          title={`赛程阶段（共 ${stages.length} 个）`}
          extra={
            <Button
              type="primary"
              size="small"
              icon={<PlusOutlined />}
              onClick={() =>
                commit((d) => {
                  const n = d.stages.length + 1;
                  const defaultTrack = d.tracks[0]?.track_id || "default";
                  const defaultGame = d.games[0]?.game_id;
                  d.stages.push({
                    stage_id: `stage_${n}`,
                    name: `阶段 ${n}`,
                    order: n,
                    status: "pending",
                    start_time: null,
                    end_time: null,
                    game_selection: {
                      min_games: 1,
                      max_games: Math.max(1, d.games.length),
                      allow_change_after_submit: false,
                      duplicate_games_allowed: false,
                    },
                    submission_policy: {
                      quota_mode: "unlimited",
                      quota_scope: "participant_total",
                      max_count: null,
                      require_higher_score: false,
                    },
                    track_pools: defaultGame
                      ? {
                          [defaultTrack]: {
                            [defaultGame]: [
                              { task_id: "t1", title: "课题曲 1", subtitle: null, jacket_url: null },
                            ],
                          },
                        }
                      : { [defaultTrack]: {} },
                    task_aggregation: { mode: "sum", top_n: null },
                    game_aggregation: { mode: "sum", top_n: null },
                    sync_policies: {},
                  });
                  setSelectedStageIdx(d.stages.length - 1);
                })
              }
            >
              新增阶段
            </Button>
          }
        >
          <Space wrap>
            {stages.map((s, idx) => {
              const sErrCount = errorsUnder(`stages[${idx}]`).length;
              return (
                <Tag
                  key={`${s.stage_id}-${idx}`}
                  color={sErrCount > 0 ? "error" : idx === safeStageIdx ? "blue" : "default"}
                  style={{
                    cursor: "pointer",
                    padding: "4px 10px",
                    fontSize: 13,
                    fontWeight: idx === safeStageIdx ? 600 : undefined,
                  }}
                  closable={stages.length > 1}
                  onClick={() => setSelectedStageIdx(idx)}
                  onClose={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    commit((d) => {
                      removeStageAt(d, idx);
                    });
                    setSelectedStageIdx(Math.max(0, idx - 1));
                  }}
                >
                  {s.name || s.stage_id || `阶段 #${idx + 1}`} ({s.stage_id || "未填ID"})
                  {sErrCount > 0 ? ` · ${sErrCount} 错` : ""}
                </Tag>
              );
            })}
          </Space>
        </Card>

        {activeStage ? (
          <Card size="small" title={`正在编辑阶段：${activeStage.name || activeStage.stage_id}`}>
            <Space direction="vertical" size={16} style={{ width: "100%" }}>
              <Row gutter={[12, 12]}>
                <Col xs={12} sm={6}>
                  <FieldLabel title="阶段 ID" />
                  <BlurCommitInput
                    status={errorFor(`stages[${safeStageIdx}].stage_id`) ? "error" : undefined}
                    value={activeStage.stage_id}
                    onCommit={(nextId) => {
                      let ok = false;
                      commit((d) => {
                        ok = renameStageId(d, safeStageIdx, nextId);
                      });
                      return ok;
                    }}
                  />
                  <InlineError msg={errorFor(`stages[${safeStageIdx}].stage_id`)} />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="阶段名称" />
                  <Input
                    status={errorFor(`stages[${safeStageIdx}].name`) ? "error" : undefined}
                    value={activeStage.name}
                    onChange={(e) => updateActiveStage((s) => { s.name = e.target.value; })}
                  />
                  <InlineError msg={errorFor(`stages[${safeStageIdx}].name`)} />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="阶段状态" />
                  <Select
                    style={{ width: "100%" }}
                    value={activeStage.status}
                    onChange={(v) => updateActiveStage((s) => { s.status = v; })}
                    options={STAGE_STATUS_OPTIONS}
                  />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="阶段排序序号" />
                  <InputNumber
                    style={{ width: "100%" }}
                    min={1}
                    precision={0}
                    value={activeStage.order ?? 1}
                    onChange={(v) => updateActiveStage((s) => { s.order = Number(v || 1); })}
                  />
                </Col>
              </Row>

              <Row gutter={[16, 16]}>
                <Col xs={24} lg={12}>
                  <Card size="small" type="inner" title="选游规则（例如 8 选 3）">
                    <Row gutter={[12, 12]}>
                      <Col span={12}>
                        <FieldLabel title="最少选游数" tip="选手在本阶段至少要选择几款游戏" />
                        <InputNumber
                          style={{ width: "100%" }}
                          min={1}
                          precision={0}
                          status={
                            errorFor(`stages[${safeStageIdx}].game_selection.min_games`)
                              ? "error"
                              : undefined
                          }
                          value={activeStage.game_selection?.min_games ?? 1}
                          onChange={(v) =>
                            updateActiveStage((s) => {
                              s.game_selection.min_games = Math.max(1, Number(v || 1));
                            })
                          }
                        />
                        <InlineError
                          msg={errorFor(`stages[${safeStageIdx}].game_selection.min_games`)}
                        />
                      </Col>
                      <Col span={12}>
                        <FieldLabel title="最多选游数" tip="选手在本阶段最多可选几款游戏" />
                        <InputNumber
                          style={{ width: "100%" }}
                          min={1}
                          precision={0}
                          status={
                            errorFor(`stages[${safeStageIdx}].game_selection.max_games`)
                              ? "error"
                              : undefined
                          }
                          value={activeStage.game_selection?.max_games ?? 1}
                          onChange={(v) =>
                            updateActiveStage((s) => {
                              s.game_selection.max_games = Math.max(
                                s.game_selection.min_games || 1,
                                Number(v || 1),
                              );
                            })
                          }
                        />
                        <InlineError
                          msg={errorFor(`stages[${safeStageIdx}].game_selection.max_games`)}
                        />
                      </Col>
                      <Col span={24}>
                        <Checkbox
                          checked={Boolean(activeStage.game_selection?.allow_change_after_submit)}
                          onChange={(e) =>
                            updateActiveStage((s) => {
                              s.game_selection.allow_change_after_submit = e.target.checked;
                            })
                          }
                        >
                          允许在首次录分后更换所选游戏（默认关闭，防刷榜）
                        </Checkbox>
                      </Col>
                    </Row>
                  </Card>
                </Col>

                <Col xs={24} lg={12}>
                  <Card size="small" type="inner" title="提交与改分配额策略">
                    <Row gutter={[12, 12]}>
                      <Col span={12}>
                        <FieldLabel title="配额模式" tip="决定是否限制选手重复刷分更新次数" />
                        <Select
                          style={{ width: "100%" }}
                          value={activeStage.submission_policy?.quota_mode || "unlimited"}
                          onChange={(v) =>
                            updateActiveStage((s) => {
                              s.submission_policy.quota_mode = v;
                              if (v !== "unlimited" && s.submission_policy.max_count == null) {
                                s.submission_policy.max_count = 3;
                              }
                            })
                          }
                          options={QUOTA_MODE_OPTIONS}
                        />
                      </Col>
                      <Col span={12}>
                        <FieldLabel title="计数范围" tip="次数是全阶段共享，还是按每个游戏/每首曲单独算" />
                        <Select
                          style={{ width: "100%" }}
                          disabled={activeStage.submission_policy?.quota_mode === "unlimited"}
                          value={activeStage.submission_policy?.quota_scope || "participant_total"}
                          onChange={(v) =>
                            updateActiveStage((s) => {
                              s.submission_policy.quota_scope = v;
                            })
                          }
                          options={QUOTA_SCOPE_OPTIONS}
                        />
                      </Col>
                      {activeStage.submission_policy?.quota_mode !== "unlimited" ? (
                        <Col span={12}>
                          <FieldLabel title="最大允许次数" />
                          <InputNumber
                            style={{ width: "100%" }}
                            min={0}
                            precision={0}
                            value={activeStage.submission_policy?.max_count ?? 3}
                            onChange={(v) =>
                              updateActiveStage((s) => {
                                s.submission_policy.max_count = Number(v ?? 0);
                              })
                            }
                          />
                        </Col>
                      ) : null}
                      <Col span={24}>
                        <Checkbox
                          checked={Boolean(activeStage.submission_policy?.require_higher_score)}
                          onChange={(e) =>
                            updateActiveStage((s) => {
                              s.submission_policy.require_higher_score = e.target.checked;
                            })
                          }
                        >
                          仅允许提交高于历史最高分的成绩（防止误录低分覆盖）
                        </Checkbox>
                      </Col>
                    </Row>
                  </Card>
                </Col>
              </Row>

              <Row gutter={[12, 12]}>
                <Col xs={24} sm={12}>
                  <FieldLabel title="单游戏内课题曲汇总方式" tip="把同一游戏下多首课题曲的得分合成为该游戏总分" />
                  <Space.Compact style={{ width: "100%" }}>
                    <Select
                      style={{ flex: 1 }}
                      value={activeStage.task_aggregation?.mode || "sum"}
                      onChange={(v) =>
                        updateActiveStage((s) => {
                          s.task_aggregation = {
                            mode: v,
                            top_n: v === "top_n" ? s.task_aggregation?.top_n || 3 : null,
                          };
                        })
                      }
                      options={AGGREGATION_MODE_OPTIONS}
                    />
                    {activeStage.task_aggregation?.mode === "top_n" ? (
                      <InputNumber
                        min={1}
                        precision={0}
                        placeholder="N"
                        value={activeStage.task_aggregation?.top_n ?? 3}
                        onChange={(v) =>
                          updateActiveStage((s) => {
                            s.task_aggregation.top_n = Number(v || 1);
                          })
                        }
                      />
                    ) : null}
                  </Space.Compact>
                </Col>
                <Col xs={24} sm={12}>
                  <FieldLabel title="跨游戏阶段总分汇总方式" tip="把所选多款游戏的得分合成为本阶段总分" />
                  <Space.Compact style={{ width: "100%" }}>
                    <Select
                      style={{ flex: 1 }}
                      value={activeStage.game_aggregation?.mode || "sum"}
                      onChange={(v) =>
                        updateActiveStage((s) => {
                          s.game_aggregation = {
                            mode: v,
                            top_n: v === "top_n" ? s.game_aggregation?.top_n || 3 : null,
                          };
                        })
                      }
                      options={AGGREGATION_MODE_OPTIONS}
                    />
                    {activeStage.game_aggregation?.mode === "top_n" ? (
                      <InputNumber
                        min={1}
                        precision={0}
                        placeholder="N"
                        value={activeStage.game_aggregation?.top_n ?? 3}
                        onChange={(v) =>
                          updateActiveStage((s) => {
                            s.game_aggregation.top_n = Number(v || 1);
                          })
                        }
                      />
                    ) : null}
                  </Space.Compact>
                </Col>
              </Row>

              <Divider orientation="left" style={{ margin: "4px 0" }}>
                课题曲库（直接选择「赛道 × 游戏」管理课题曲，无需手敲键名）
              </Divider>

              {(() => {
                const stagePoolErrs = errorsUnder(`stages[${safeStageIdx}].track_pools`);
                return stagePoolErrs.length > 0 ? (
                  <Alert
                    type="error"
                    showIcon
                    message={`本阶段课题曲库有 ${stagePoolErrs.length} 处问题`}
                    description={
                      <Space direction="vertical" size={4} style={{ width: "100%" }}>
                        {stagePoolErrs.map((issue) => (
                          <Space key={issue.id} wrap size={6}>
                            <Text style={{ fontSize: 12 }}>
                              <strong>{issue.location}</strong>：{issue.message}
                            </Text>
                            {issue.trackId && issue.poolGameId ? (
                              <Button
                                size="small"
                                type="link"
                                style={{ padding: 0, height: "auto" }}
                                onClick={() => jumpToIssue(issue)}
                              >
                                切换到此曲库
                              </Button>
                            ) : null}
                          </Space>
                        ))}
                      </Space>
                    }
                  />
                ) : null;
              })()}

              <Space wrap>
                <Text strong>赛道：</Text>
                <Select
                  style={{ width: 210, maxWidth: "100%" }}
                  value={poolTrackId || undefined}
                  onChange={setPoolTrackId}
                  options={tracks.map((t) => {
                    const tErr = errorsUnder(`stages[${safeStageIdx}].track_pools.${t.track_id}`).length;
                    return {
                      value: t.track_id,
                      label: `${t.name || t.track_id} (${t.track_id})${tErr ? ` · ${tErr} 错` : ""}`,
                    };
                  })}
                />
                <Text strong>游戏：</Text>
                <Select
                  style={{ width: 240, maxWidth: "100%" }}
                  value={poolGameId || undefined}
                  onChange={setPoolGameId}
                  options={games.map((g) => {
                    const count =
                      activeStage?.track_pools?.[poolTrackId]?.[g.game_id]?.length || 0;
                    const pErr = errorsUnder(
                      `stages[${safeStageIdx}].track_pools.${poolTrackId}.${g.game_id}`,
                    ).length;
                    return {
                      value: g.game_id,
                      label: `${g.name || g.game_id} (${g.game_id}) · ${count} 首${pErr ? ` · ${pErr} 错` : ""}`,
                    };
                  })}
                />
                <Button
                  type="dashed"
                  icon={<PlusOutlined />}
                  disabled={!poolTrackId || !poolGameId}
                  onClick={() =>
                    setPoolTasks([
                      ...activeTasks,
                      {
                        task_id: `t${activeTasks.length + 1}`,
                        title: `课题曲 ${activeTasks.length + 1}`,
                        subtitle: null,
                        jacket_url: null,
                      },
                    ])
                  }
                >
                  手工添加
                </Button>
                {onSearchCatalog ? (
                  <Button
                    type="primary"
                    ghost
                    icon={<SearchOutlined />}
                    disabled={!poolTrackId || !poolGameId}
                    onClick={() => {
                      const poolGame = games.find((g) => g.game_id === poolGameId);
                      setPickerTargetIdx(null);
                      setPickerGameCode(poolGame?.provider_game_code || undefined);
                      setPickerQuery("");
                      setPickerError("");
                      setPickerItems([]);
                      setPickerAddedCount(0);
                      setPickerOpen(true);
                    }}
                  >
                    从曲库选曲
                  </Button>
                ) : null}
              </Space>

              <Table<any>
                size="small"
                pagination={false}
                scroll={{ x: "max-content" }}
                rowKey={(_, i) => String(i)}
                dataSource={activeTasks}
                locale={{ emptyText: "当前赛道/游戏暂无课题曲，点击上方「从曲库选曲」或「手工添加」" }}
                columns={[
                  {
                    title: "曲绘",
                    width: 60,
                    render: (_, t) => {
                      const img = safeImageUrl(t.jacket_url);
                      return img ? (
                        <Image
                          width={38}
                          height={38}
                          src={img}
                          style={{ borderRadius: 6, objectFit: "cover" }}
                        />
                      ) : (
                        <Text type="secondary">—</Text>
                      );
                    },
                  },
                  {
                    title: "课题 ID",
                    width: 140,
                    render: (_, t, idx) => {
                      const err = errorFor(
                        `stages[${safeStageIdx}].track_pools.${poolTrackId}.${poolGameId}[${idx}].task_id`,
                      );
                      return (
                        <div>
                          <Input
                            size="small"
                            status={err ? "error" : undefined}
                            value={t.task_id}
                            onChange={(e) => {
                              const copy = clone(activeTasks);
                              copy[idx].task_id = e.target.value;
                              setPoolTasks(copy);
                            }}
                          />
                          <InlineError msg={err} />
                        </div>
                      );
                    },
                  },
                  {
                    title: "课题曲名称",
                    render: (_, t, idx) => (
                      <Space direction="vertical" size={4} style={{ width: "100%" }}>
                        <Input
                          size="small"
                          value={t.title || ""}
                          placeholder="曲名"
                          onChange={(e) => {
                            const copy = clone(activeTasks);
                            copy[idx].title = e.target.value || null;
                            setPoolTasks(copy);
                          }}
                        />
                        {t.chart_ref ? (
                          <Tag
                            color="geekblue"
                            closable
                            onClose={() => {
                              const copy = clone(activeTasks);
                              copy[idx].chart_ref = null;
                              setPoolTasks(copy);
                            }}
                            style={{ marginInlineEnd: 0, width: "fit-content" }}
                          >
                            曲库 {t.chart_ref.game_code} #{t.chart_ref.song_id}
                            {t.chart_ref.chart_type ? ` · ${t.chart_ref.chart_type}` : ""}
                          </Tag>
                        ) : null}
                      </Space>
                    ),
                  },
                  {
                    title: "副标题 / 难度说明（可选）",
                    width: 170,
                    render: (_, t, idx) => (
                      <Input
                        size="small"
                        value={t.subtitle || ""}
                        placeholder="如 MASTER 14+"
                        onChange={(e) => {
                          const copy = clone(activeTasks);
                          copy[idx].subtitle = e.target.value || null;
                          setPoolTasks(copy);
                        }}
                      />
                    ),
                  },
                  {
                    title: "曲绘 URL（可选）",
                    render: (_, t, idx) => {
                      const err = errorFor(
                        `stages[${safeStageIdx}].track_pools.${poolTrackId}.${poolGameId}[${idx}].jacket_url`,
                      );
                      return (
                        <div>
                          <Input
                            size="small"
                            status={err ? "error" : undefined}
                            value={t.jacket_url || ""}
                            placeholder="https://..."
                            onChange={(e) => {
                              const copy = clone(activeTasks);
                              copy[idx].jacket_url = e.target.value.trim() || null;
                              setPoolTasks(copy);
                            }}
                          />
                          <InlineError msg={err} />
                        </div>
                      );
                    },
                  },
                  {
                    title: "操作",
                    width: onSearchCatalog ? 84 : 50,
                    render: (_, __, idx) => (
                      <Space size={2}>
                        {onSearchCatalog ? (
                          <Tooltip title="从曲库替换此课题曲">
                            <Button
                              size="small"
                              type="text"
                              icon={<SearchOutlined />}
                              onClick={() => {
                                const poolGame = games.find((g) => g.game_id === poolGameId);
                                setPickerTargetIdx(idx);
                                setPickerGameCode(
                                  activeTasks[idx]?.chart_ref?.game_code ||
                                    poolGame?.provider_game_code ||
                                    undefined,
                                );
                                setPickerQuery(activeTasks[idx]?.title || "");
                                setPickerError("");
                                setPickerItems([]);
                                setPickerAddedCount(0);
                                setPickerOpen(true);
                              }}
                            />
                          </Tooltip>
                        ) : null}
                        <Button
                          size="small"
                          type="text"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={() => setPoolTasks(activeTasks.filter((_, i) => i !== idx))}
                        />
                      </Space>
                    ),
                  },
                ]}
              />

              <Modal
                title={
                  pickerTargetIdx !== null
                    ? "从 arcade-helper 曲库替换课题曲"
                    : "从 arcade-helper 曲库选曲添加"
                }
                open={pickerOpen}
                onCancel={() => setPickerOpen(false)}
                footer={
                  <Space>
                    {pickerAddedCount > 0 ? (
                      <Tag color="success">本次已添加 {pickerAddedCount} 首</Tag>
                    ) : null}
                    <Button onClick={() => setPickerOpen(false)}>关闭</Button>
                  </Space>
                }
                width={760}
              >
                <Space direction="vertical" size={12} style={{ width: "100%" }}>
                  <Space wrap style={{ width: "100%" }}>
                    <Select
                      allowClear
                      showSearch
                      optionFilterProp="label"
                      style={{ width: 220, maxWidth: "100%" }}
                      placeholder="全部已导入游戏"
                      value={pickerGameCode}
                      onChange={(val) => setPickerGameCode(val || undefined)}
                      options={catalogGames.map((g) => ({
                        value: g.game_code,
                        label: g.label,
                      }))}
                    />
                    <Input.Search
                      style={{ width: 380, maxWidth: "100%" }}
                      placeholder="输入曲名、别名或歌曲 ID 搜索"
                      enterButton="搜索"
                      loading={pickerLoading}
                      value={pickerQuery}
                      onChange={(e) => setPickerQuery(e.target.value)}
                      onSearch={async (raw) => {
                        const q = raw.trim();
                        if (!q || !onSearchCatalog) return;
                        setPickerLoading(true);
                        setPickerError("");
                        try {
                          const res = await onSearchCatalog(q, pickerGameCode);
                          setPickerItems(res.items || []);
                        } catch (err: any) {
                          setPickerError(err.message || "搜索曲库失败");
                        } finally {
                          setPickerLoading(false);
                        }
                      }}
                    />
                  </Space>

                  {pickerError ? <Alert type="error" message={pickerError} /> : null}

                  <Spin spinning={pickerLoading}>
                    {pickerItems.length === 0 ? (
                      <Empty
                        description={
                          pickerQuery.trim()
                            ? "未找到匹配曲目，可尝试曲名别名或切换曲库游戏"
                            : "输入曲名、别名或歌曲 ID 开始搜索"
                        }
                      />
                    ) : (
                      <Space
                        direction="vertical"
                        size={10}
                        style={{ width: "100%", maxHeight: 440, overflowY: "auto" }}
                      >
                        {pickerItems.map((song) => {
                          const img = safeImageUrl(song.jacket_url);
                          const applySelection = (chart: CatalogChartOption | null) => {
                            const nextTask = {
                              task_id:
                                pickerTargetIdx !== null
                                  ? activeTasks[pickerTargetIdx]?.task_id || `t${pickerTargetIdx + 1}`
                                  : (() => {
                                      const used = new Set(activeTasks.map((x: any) => x.task_id));
                                      let n = activeTasks.length + 1;
                                      while (used.has(`t${n}`)) n += 1;
                                      return `t${n}`;
                                    })(),
                              title: song.title,
                              subtitle: chart ? chart.label : song.artist || null,
                              jacket_url: song.jacket_url || null,
                              chart_ref: chart
                                ? chart.chart_ref
                                : {
                                    game_code: song.game_code,
                                    song_id: song.song_id,
                                    chart_type: null,
                                    level_index: null,
                                  },
                            };
                            if (pickerTargetIdx !== null) {
                              const copy = clone(activeTasks);
                              copy[pickerTargetIdx] = {
                                ...copy[pickerTargetIdx],
                                ...nextTask,
                              };
                              setPoolTasks(copy);
                              setPickerOpen(false);
                            } else {
                              setPoolTasks([...activeTasks, nextTask]);
                              setPickerAddedCount((c) => c + 1);
                            }
                          };
                          return (
                            <Card
                              key={`${song.game_code}:${song.song_id}`}
                              size="small"
                              styles={{ body: { padding: 10 } }}
                            >
                              <Space align="start" size={12} style={{ width: "100%" }}>
                                {img ? (
                                  <Image
                                    width={48}
                                    height={48}
                                    src={img}
                                    style={{ borderRadius: 6, objectFit: "cover" }}
                                  />
                                ) : null}
                                <Space direction="vertical" size={6} style={{ flex: 1 }}>
                                  <Space wrap size={6}>
                                    <Text strong>{song.title}</Text>
                                    <Tag>{song.game_code} #{song.song_id}</Tag>
                                    {song.artist ? (
                                      <Text type="secondary" style={{ fontSize: 12 }}>
                                        {song.artist}
                                      </Text>
                                    ) : null}
                                  </Space>
                                  <Space wrap size={6}>
                                    {song.charts.map((chart) => (
                                      <Button
                                        key={`${chart.chart_type}-${chart.level_index}`}
                                        size="small"
                                        onClick={() => applySelection(chart)}
                                      >
                                        {chart.label}
                                      </Button>
                                    ))}
                                    <Button
                                      size="small"
                                      type="dashed"
                                      onClick={() => applySelection(null)}
                                    >
                                      整曲添加（不限谱面）
                                    </Button>
                                  </Space>
                                </Space>
                              </Space>
                            </Card>
                          );
                        })}
                      </Space>
                    )}
                  </Spin>
                </Space>
              </Modal>

              {providers.length > 0 ? (
                <>
                  <Divider orientation="left" style={{ margin: "4px 0" }}>
                    外置自动拉分策略（可选）
                  </Divider>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    当前已注册拉分源：{providers.map((p) => p.display_name || p.provider_id).join("、")}（如需配置定时拉分，可在 JSON 源码中的 sync_policies 字段微调）。
                  </Text>
                </>
              ) : null}
            </Space>
          </Card>
        ) : null}
      </Space>
    );
  };

  const renderStepLeaderboards = () => (
    <Space direction="vertical" size={14} style={{ width: "100%" }}>
      <Alert
        type="info"
        showIcon
        message="榜单决定向选手展示哪些排名（可同时建个人榜与团队榜），统计阶段、限定赛道和破平排序键均自动联动前面步骤的配置。"
      />

      <Button
        type="primary"
        icon={<PlusOutlined />}
        onClick={() =>
          commit((d) => {
            const n = d.leaderboards.length + 1;
            d.leaderboards.push({
              leaderboard_id: `board_${n}`,
              title: `榜单 ${n}`,
              subject: "participant",
              stage_ids: d.stages.length ? [d.stages[0].stage_id] : [],
              track_id: null,
              team_aggregation: null,
              sort_keys: [{ field: "total_points", order: "desc" }],
              cutoff: null,
            });
          })
        }
      >
        新增榜单
      </Button>

      {!leaderboards.length ? (
        <Empty description="暂无榜单配置" />
      ) : (
        leaderboards.map((board, bIdx) => (
          <Card
            key={bIdx}
            size="small"
            title={`榜单 #${bIdx + 1}：${board.title || board.leaderboard_id}`}
            extra={
              <Button
                size="small"
                type="text"
                danger
                icon={<DeleteOutlined />}
                onClick={() =>
                  commit((d) => {
                    d.leaderboards.splice(bIdx, 1);
                  })
                }
              >
                删除榜单
              </Button>
            }
          >
            <Space direction="vertical" size={12} style={{ width: "100%" }}>
              <Row gutter={[12, 12]}>
                <Col xs={12} sm={6}>
                  <FieldLabel title="榜单 ID" />
                  <Input
                    status={errorFor(`leaderboards[${bIdx}].leaderboard_id`) ? "error" : undefined}
                    value={board.leaderboard_id}
                    onChange={(e) =>
                      commit((d) => {
                        d.leaderboards[bIdx].leaderboard_id = e.target.value;
                      })
                    }
                  />
                  <InlineError msg={errorFor(`leaderboards[${bIdx}].leaderboard_id`)} />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="榜单标题" />
                  <Input
                    status={errorFor(`leaderboards[${bIdx}].title`) ? "error" : undefined}
                    value={board.title}
                    onChange={(e) =>
                      commit((d) => {
                        d.leaderboards[bIdx].title = e.target.value;
                      })
                    }
                  />
                  <InlineError msg={errorFor(`leaderboards[${bIdx}].title`)} />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="榜单对象" />
                  <Select
                    style={{ width: "100%" }}
                    value={board.subject || "participant"}
                    onChange={(v) =>
                      commit((d) => {
                        d.leaderboards[bIdx].subject = v;
                        if (v === "team" && !d.leaderboards[bIdx].team_aggregation) {
                          d.leaderboards[bIdx].team_aggregation = {
                            mode: "sum_member_totals",
                            top_k: null,
                            formula: null,
                          };
                        }
                        if (v === "participant") {
                          d.leaderboards[bIdx].team_aggregation = null;
                        }
                      })
                    }
                    options={LEADERBOARD_SUBJECT_OPTIONS}
                  />
                </Col>
                <Col xs={12} sm={6}>
                  <FieldLabel title="限定赛道（可选）" tip="留空则统计全部赛道选手" />
                  <Select
                    allowClear
                    style={{ width: "100%" }}
                    placeholder="全部赛道"
                    value={board.track_id || undefined}
                    onChange={(v) =>
                      commit((d) => {
                        d.leaderboards[bIdx].track_id = v || null;
                      })
                    }
                    options={tracks.map((t) => ({
                      value: t.track_id,
                      label: `${t.name || t.track_id} (${t.track_id})`,
                    }))}
                  />
                </Col>
                <Col xs={24} sm={12}>
                  <FieldLabel title="统计哪些阶段的成绩（至少选 1 个）" />
                  <Select
                    mode="multiple"
                    status={errorFor(`leaderboards[${bIdx}].stage_ids`) ? "error" : undefined}
                    style={{ width: "100%" }}
                    value={board.stage_ids || []}
                    onChange={(vals: string[]) =>
                      commit((d) => {
                        d.leaderboards[bIdx].stage_ids = vals;
                      })
                    }
                    options={stages.map((s) => ({
                      value: s.stage_id,
                      label: `${s.name || s.stage_id} (${s.stage_id})`,
                    }))}
                  />
                  <InlineError msg={errorFor(`leaderboards[${bIdx}].stage_ids`)} />
                </Col>
                <Col xs={24} sm={12}>
                  <FieldLabel title="晋级线标记（可选）" tip="在榜单第 N 名下方高亮画出晋级线" />
                  <Space>
                    <Switch
                      checked={Boolean(board.cutoff)}
                      onChange={(on) =>
                        commit((d) => {
                          d.leaderboards[bIdx].cutoff = on
                            ? { rank: 16, label: "晋级线" }
                            : null;
                        })
                      }
                    />
                    {board.cutoff ? (
                      <>
                        <span>前</span>
                        <InputNumber
                          size="small"
                          min={1}
                          precision={0}
                          style={{ width: 80 }}
                          value={board.cutoff.rank}
                          onChange={(v) =>
                            commit((d) => {
                              d.leaderboards[bIdx].cutoff.rank = Math.max(1, Number(v || 1));
                            })
                          }
                        />
                        <span>名，标签：</span>
                        <Input
                          size="small"
                          style={{ width: 130 }}
                          value={board.cutoff.label}
                          onChange={(e) =>
                            commit((d) => {
                              d.leaderboards[bIdx].cutoff.label = e.target.value;
                            })
                          }
                        />
                      </>
                    ) : (
                      <Text type="secondary">不设晋级线</Text>
                    )}
                  </Space>
                </Col>
                <Col xs={24} sm={12}>
                  <FieldLabel
                    title="完赛与晋级门槛"
                    tip="控制所选游戏传分未完成时是否允许进入正式排名与晋级名额；开启后未完赛选手将单列在下方未完赛区"
                  />
                  <Select
                    style={{ width: "100%" }}
                    value={board.completion_requirement || "none"}
                    onChange={(v) =>
                      commit((d) => {
                        d.leaderboards[bIdx].completion_requirement = v;
                      })
                    }
                    options={COMPLETION_REQUIREMENT_OPTIONS}
                  />
                </Col>
              </Row>

              {board.subject === "team" ? (
                <Card size="small" type="inner" title="团队总分汇总方式">
                  <Space direction="vertical" size={10} style={{ width: "100%" }}>
                    <Row gutter={12}>
                      <Col xs={24} sm={12}>
                        <Select
                          style={{ width: "100%" }}
                          value={board.team_aggregation?.mode || "sum_member_totals"}
                          onChange={(v) =>
                            commit((d) => {
                              d.leaderboards[bIdx].team_aggregation = {
                                mode: v,
                                top_k: v === "top_k_members" ? 3 : null,
                                formula: v === "formula" ? "member_sum" : null,
                              };
                            })
                          }
                          options={TEAM_AGGREGATION_OPTIONS}
                        />
                      </Col>
                      {board.team_aggregation?.mode === "top_k_members" ? (
                        <Col xs={24} sm={12}>
                          <InputNumber
                            style={{ width: "100%" }}
                            min={1}
                            precision={0}
                            addonBefore="取前 K 名"
                            value={board.team_aggregation?.top_k ?? 3}
                            onChange={(v) =>
                              commit((d) => {
                                d.leaderboards[bIdx].team_aggregation.top_k = Math.max(
                                  1,
                                  Number(v || 1),
                                );
                              })
                            }
                          />
                        </Col>
                      ) : null}
                    </Row>
                    {board.team_aggregation?.mode === "formula" ? (
                      <>
                        <Input
                          className="dr-mono"
                          status={
                            errorFor(`leaderboards[${bIdx}].team_aggregation.formula`)
                              ? "error"
                              : undefined
                          }
                          placeholder="例如 member_sum + member_max * 0.2"
                          value={board.team_aggregation?.formula || ""}
                          onChange={(e) =>
                            commit((d) => {
                              d.leaderboards[bIdx].team_aggregation.formula = e.target.value;
                            })
                          }
                        />
                        <InlineError
                          msg={errorFor(`leaderboards[${bIdx}].team_aggregation.formula`)}
                        />
                        <Space wrap size={[6, 6]}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            可用团队变量：
                          </Text>
                          {TEAM_FORMULA_VARS.map((v) => (
                            <Tooltip key={v.key} title={v.desc}>
                              <Tag
                                color="blue"
                                style={{ cursor: "pointer" }}
                                onClick={() =>
                                  commit((d) => {
                                    const prev = d.leaderboards[bIdx].team_aggregation.formula || "";
                                    d.leaderboards[bIdx].team_aggregation.formula = prev
                                      ? `${prev} + ${v.key}`
                                      : v.key;
                                  })
                                }
                              >
                                {v.key}
                              </Tag>
                            </Tooltip>
                          ))}
                        </Space>
                        <Space wrap size={[6, 6]}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            示例：
                          </Text>
                          {TEAM_FORMULA_EXAMPLES.map((ex) => (
                            <Tag
                              key={ex.expr}
                              style={{ cursor: "pointer" }}
                              onClick={() =>
                                commit((d) => {
                                  d.leaderboards[bIdx].team_aggregation.formula = ex.expr;
                                })
                              }
                            >
                              {ex.label}: <code>{ex.expr}</code>
                            </Tag>
                          ))}
                        </Space>
                      </>
                    ) : null}
                  </Space>
                </Card>
              ) : null}

              <div>
                <Space style={{ marginBottom: 6 }}>
                  <FieldLabel
                    title="排名与多级破平顺序（自上而下依次比较）"
                    tip="第 1 项通常为总分降序；总分相同时按第 2 项破平指标比较"
                  />
                  <Button
                    size="small"
                    type="dashed"
                    icon={<PlusOutlined />}
                    onClick={() =>
                      commit((d) => {
                        d.leaderboards[bIdx].sort_keys = [
                          ...(d.leaderboards[bIdx].sort_keys || []),
                          { field: allTieMetricOptions[0]?.value || "total_points", order: "desc" },
                        ];
                      })
                    }
                  >
                    添加破平键
                  </Button>
                </Space>
                <Space direction="vertical" size={6} style={{ width: "100%" }}>
                  {(board.sort_keys || []).map((sk: any, sIdx: number) => (
                    <Row key={sIdx} gutter={8} align="middle">
                      <Col xs={14} sm={12}>
                        <Select
                          size="small"
                          style={{ width: "100%" }}
                          value={sk.field}
                          onChange={(v) =>
                            commit((d) => {
                              d.leaderboards[bIdx].sort_keys[sIdx].field = v;
                            })
                          }
                          options={
                            sortFieldOptions.some((o) => o.value === sk.field)
                              ? sortFieldOptions
                              : [...sortFieldOptions, { value: sk.field, label: sk.field }]
                          }
                        />
                      </Col>
                      <Col xs={7} sm={8}>
                        <Select
                          size="small"
                          style={{ width: "100%" }}
                          value={sk.order || "desc"}
                          onChange={(v) =>
                            commit((d) => {
                              d.leaderboards[bIdx].sort_keys[sIdx].order = v;
                            })
                          }
                          options={SORT_ORDER_OPTIONS}
                        />
                      </Col>
                      <Col xs={3}>
                        <Button
                          size="small"
                          type="text"
                          danger
                          icon={<DeleteOutlined />}
                          disabled={(board.sort_keys || []).length <= 1}
                          onClick={() =>
                            commit((d) => {
                              d.leaderboards[bIdx].sort_keys.splice(sIdx, 1);
                            })
                          }
                        />
                      </Col>
                    </Row>
                  ))}
                </Space>
              </div>
            </Space>
          </Card>
        ))
      )}
    </Space>
  );

  return (
    <Space direction="vertical" size={14} style={{ width: "100%" }}>
      <Space wrap style={{ justifyContent: "space-between", width: "100%" }}>
        <Segmented
          value={mode}
          onChange={(v) => handleModeSwitch(v as "guided" | "json")}
          options={[
            { label: "可视化引导配置", value: "guided", icon: <FormOutlined /> },
            { label: "JSON 源码（专家模式）", value: "json", icon: <CodeOutlined /> },
          ]}
        />
        <Space wrap>
          <Dropdown
            menu={{
              items: [
                ...RULE_TEMPLATES.map((tpl) => ({
                  key: tpl.id,
                  label: (
                    <div>
                      <Text strong>{tpl.label}</Text>
                      <div>
                        <Text type="secondary" style={{ fontSize: 11 }}>
                          {tpl.description}
                        </Text>
                      </div>
                    </div>
                  ),
                  onClick: () => applyTemplateSpec(tpl.spec),
                })),
                ...(template
                  ? [
                      {
                        key: "custom_default",
                        label: "恢复默认 8选3 模板",
                        onClick: () => applyTemplateSpec(template),
                      },
                    ]
                  : []),
              ],
            }}
          >
            <Button icon={<AppstoreAddOutlined />}>从模板快速载入</Button>
          </Dropdown>
          {mode === "json" ? (
            <Button
              onClick={() => {
                const parsed = parseRuleJson(jsonText);
                if (!parsed.ok) {
                  setJsonError(parsed.error);
                  return;
                }
                setJsonText(JSON.stringify(parsed.value, null, 2));
                setJsonError("");
                onChange(parsed.value);
              }}
            >
              格式化 JSON
            </Button>
          ) : null}
        </Space>
      </Space>

      {jsonError ? <Alert type="error" showIcon message={jsonError} /> : null}

      {!jsonError && ruleErrors.length > 0 ? (
        <Alert
          type="error"
          showIcon
          message={`当前规则存在 ${ruleErrors.length} 处必填或格式错误（修正后才可保存 / 创建）`}
          description={
            <Space direction="vertical" size={4} style={{ width: "100%", maxHeight: 180, overflowY: "auto" }}>
              {ruleErrors.map((issue) => (
                <Space key={issue.id} wrap size={6} align="baseline">
                  <Tag color="error" style={{ marginInlineEnd: 0 }}>
                    {issue.location}
                  </Tag>
                  <Text style={{ fontSize: 12 }}>{issue.message}</Text>
                  <Button
                    size="small"
                    type="link"
                    style={{ padding: 0, height: "auto", fontSize: 12 }}
                    onClick={() => jumpToIssue(issue)}
                  >
                    定位修改
                  </Button>
                </Space>
              ))}
            </Space>
          }
        />
      ) : null}

      {!jsonError && ruleErrors.length === 0 && ruleWarnings.length > 0 ? (
        <Alert
          type="warning"
          showIcon
          message={`规则校验已通过，但有 ${ruleWarnings.length} 项配置提醒`}
          description={
            <Space direction="vertical" size={4} style={{ width: "100%", maxHeight: 140, overflowY: "auto" }}>
              {ruleWarnings.map((issue) => (
                <Space key={issue.id} wrap size={6} align="baseline">
                  <Tag color="warning" style={{ marginInlineEnd: 0 }}>
                    {issue.location}
                  </Tag>
                  <Text style={{ fontSize: 12 }}>{issue.message}</Text>
                  <Button
                    size="small"
                    type="link"
                    style={{ padding: 0, height: "auto", fontSize: 12 }}
                    onClick={() => jumpToIssue(issue)}
                  >
                    去查看
                  </Button>
                </Space>
              ))}
            </Space>
          }
        />
      ) : null}

      {mode === "guided" ? (
        <Space direction="vertical" size={16} style={{ width: "100%" }}>
          <Steps
            current={step}
            onChange={setStep}
            size="small"
            items={[
              {
                title: "1. 参赛方式",
                status: stepErrorCount(0) > 0 ? "error" : undefined,
                description:
                  stepErrorCount(0) > 0
                    ? `个人 / 团队 · ${stepErrorCount(0)} 处错误`
                    : "个人 / 团队",
              },
              {
                title: "2. 游戏与计分",
                status: stepErrorCount(1) > 0 ? "error" : undefined,
                description:
                  stepErrorCount(1) > 0
                    ? `${games.length} 款游戏 · ${stepErrorCount(1)} 处错误`
                    : `${games.length} 款游戏`,
              },
              {
                title: "3. 赛道与曲库",
                status: stepErrorCount(2) > 0 ? "error" : undefined,
                description:
                  stepErrorCount(2) > 0
                    ? `${stages.length} 个阶段 · ${stepErrorCount(2)} 处错误`
                    : `${stages.length} 个阶段`,
              },
              {
                title: "4. 榜单与晋级线",
                status: stepErrorCount(3) > 0 ? "error" : undefined,
                description:
                  stepErrorCount(3) > 0
                    ? `${leaderboards.length} 个榜单 · ${stepErrorCount(3)} 处错误`
                    : `${leaderboards.length} 个榜单`,
              },
            ]}
          />

          {step === 0
            ? renderStepParticipation()
            : step === 1
              ? renderStepGames()
              : step === 2
                ? renderStepStages()
                : renderStepLeaderboards()}

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
            <Button disabled={step === 0} onClick={() => setStep((s) => Math.max(0, s - 1))}>
              上一步
            </Button>
            {step < 3 ? (
              <Button type="primary" onClick={() => setStep((s) => Math.min(3, s + 1))}>
                下一步
              </Button>
            ) : (
              <Text type="secondary">全部 4 步已完成，可点击上方「保存规则」或「创建赛事」。</Text>
            )}
          </div>
        </Space>
      ) : (
        <Input.TextArea
          className="dr-mono"
          rows={20}
          value={jsonText}
          onChange={(e) => {
            const text = e.target.value;
            setJsonText(text);
            const parsed = parseRuleJson(text);
            if (parsed.ok) {
              onChange(parsed.value);
              setJsonError("");
            } else {
              setJsonError(parsed.error);
            }
          }}
        />
      )}
    </Space>
  );
};
