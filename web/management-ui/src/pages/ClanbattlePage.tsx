import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Timeline,
  Tooltip,
  Typography,
} from "antd";
import {
  CopyOutlined,
  ReloadOutlined,
  SearchOutlined,
  SettingOutlined,
  TeamOutlined,
} from "@ant-design/icons";
import { apiRequest, type DataSourceMeta, formatDateTime, formatNumber } from "../api/client";
import { isPlaceholderGroupName, useDirectory } from "../api/directory";
import { onManagementEvent } from "../api/events";
import { SnapshotStatusTag } from "../components/SnapshotStatusTag";
import { useThemeMode } from "../theme";
import type { GroupEntry, Profile } from "../types";

const { Text } = Typography;

type ClanView =
  | "status"
  | "daily"
  | "members"
  | "ranges"
  | "queues"
  | "carryover"
  | "people"
  | "records"
  | "settings";

const CLAN_TABS: { key: ClanView; label: string }[] = [
  { key: "status", label: "会战状态" },
  { key: "daily", label: "今日出刀" },
  { key: "members", label: "五日明细" },
  { key: "ranges", label: "刀伤分档" },
  { key: "queues", label: "登记队列" },
  { key: "carryover", label: "补偿库存" },
  { key: "people", label: "人员管理" },
  { key: "records", label: "出刀纠正" },
  { key: "settings", label: "播报设置" },
];

const formatGroupSubtext = (g: GroupEntry): string => {
  const parts: string[] = [];
  if (g.legacy_group) {
    parts.push(`群号 ${g.legacy_group}`);
  } else if (/^[0-9]+$/.test(String(g.id))) {
    parts.push(`群号 ${g.id}`);
  }
  if (g.group_openid) {
    parts.push(
      `OpenID ${g.group_openid.length > 16 ? `${g.group_openid.slice(0, 8)}…${g.group_openid.slice(-6)}` : g.group_openid}`,
    );
  } else if (!/^[0-9]+$/.test(String(g.id))) {
    parts.push(`UUID ${String(g.id).slice(0, 8)}…`);
  }
  return parts.join(" · ");
};

const STATE_LABELS: Record<string, { text: string; color: string }> = {
  bound: { text: "已关联", color: "success" },
  unbound: { text: "未绑定", color: "default" },
  invalid: { text: "失效关联", color: "warning" },
  conflict: { text: "关联冲突", color: "error" },
};

const KIND_TEXT = (value: any): string =>
  value === 0 ? "完整刀" : value === 1 ? "尾刀" : value === 0.5 ? "补偿刀" : "待核验";

const BOSS_TAG_COLORS: Record<number, string> = {
  1: "blue",
  2: "cyan",
  3: "purple",
  4: "magenta",
  5: "volcano",
};

const formatDamageWan = (value: number): string => {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value >= 10000) {
    const wan = value / 10000;
    return `${wan >= 100 ? Math.round(wan) : wan.toFixed(1)}万`;
  }
  return formatNumber(value);
};

interface DailyAttack {
  id?: number | null;
  boss: number | null;
  lap: number;
  flag: number | null;
  damage: number;
  effective_damage?: number | null;
  killed?: boolean;
  remain_time?: number | null;
  time: number;
  time_text: string;
  pending?: boolean;
}

interface DailyPlayer {
  pcrid: string;
  name: string;
  in_roster: boolean;
  knife: number;
  knife_bounds?: [number, number] | null;
  knife_label: string;
  remaining: number;
  status_group: string;
  full: number;
  tail: number;
  comp: number;
  pending: number;
  knife_pending: boolean;
  bosses: number[];
  total_damage: number;
  attacks: DailyAttack[];
  notes: string[];
}

const SOURCE_TEXT = (row: any): string =>
  row?.carry_source_id
    ? `#${row.carry_source_id}`
    : row?.manual_source
      ? `人工指定 #${row.manual_source}（待核验）`
      : "待核验 / 未使用";

interface ClanbattlePageProps {
  profile: Profile;
}

export const ClanbattlePage: React.FC<ClanbattlePageProps> = ({ profile }) => {
  const { message } = AntdApp.useApp();
  const directory = useDirectory();
  const { isDark } = useThemeMode();
  const initialGroups = profile.clanbattle_groups || profile.groups || [];
  const [groups, setGroups] = useState<GroupEntry[]>(initialGroups);
  const [groupsLoading, setGroupsLoading] = useState(false);
  const [groupId, setGroupId] = useState<string>(
    initialGroups[0]?.id ? String(initialGroups[0].id) : "",
  );
  const [showManualInput, setShowManualInput] = useState(false);
  const [manualGroup, setManualGroup] = useState<string>("");
  const [view, setView] = useState<ClanView>("status");
  const [offset, setOffset] = useState(0);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState<string>("");
  const [refreshedAt, setRefreshedAt] = useState<string>("");
  const [snapshotMeta, setSnapshotMeta] = useState<DataSourceMeta | null>(null);
  const canManualOverride = Boolean(
    profile.admin ||
      profile.capabilities.includes("clanbattle.manage") ||
      profile.capabilities.includes("clanbattle.view"),
  );

  // Settings form state
  const [settingsDraft, setSettingsDraft] = useState<{ broadcast: boolean; rankline: boolean }>({
    broadcast: false,
    rankline: false,
  });
  const [savingSettings, setSavingSettings] = useState(false);

  // People link modal
  const [linkRow, setLinkRow] = useState<any>(null);
  const [linkForm] = Form.useForm();
  const [linkSubmitting, setLinkSubmitting] = useState(false);

  // Record detail drawer
  const [recordDetail, setRecordDetail] = useState<any>(null);
  const [recordLoading, setRecordLoading] = useState(false);
  const [corrFlag, setCorrFlag] = useState<string>("auto");
  const [corrSource, setCorrSource] = useState<string>("");
  const [corrReason, setCorrReason] = useState<string>("");
  const [corrPreview, setCorrPreview] = useState<any>(null);
  const [corrPreviewing, setCorrPreviewing] = useState(false);
  const [corrSaving, setCorrSaving] = useState(false);

  // Daily scheduling filters (client-side, preserved across silent SSE refreshes)
  const [dailyMode, setDailyMode] = useState<"detail" | "summary">("detail");
  const [dailyProgress, setDailyProgress] = useState<string>("all");
  const [dailyBosses, setDailyBosses] = useState<number[]>([]);
  const [dailyBossMatch, setDailyBossMatch] = useState<"hit" | "miss">("hit");
  const [dailyKind, setDailyKind] = useState<string>("");
  const [dailySearch, setDailySearch] = useState<string>("");

  const loadGroups = useCallback(
    async (forceRefresh = false) => {
      setGroupsLoading(true);
      try {
        const res = await apiRequest<{ groups?: GroupEntry[] }>(
          "clanbattle/groups",
          undefined,
          { forceRefresh },
        );
        const next = Array.isArray(res?.groups) ? res.groups : [];
        setGroups(next);
        setGroupId((current) => {
          if (current && (next.some((g) => String(g.id) === current) || showManualInput)) {
            return current;
          }
          return next[0]?.id ? String(next[0].id) : current;
        });
      } catch {
        // Keep profile-seeded groups if the refresh call fails.
      } finally {
        setGroupsLoading(false);
      }
    },
    [showManualInput],
  );

  useEffect(() => {
    loadGroups();
  }, [loadGroups]);

  useEffect(() => {
    if (!groupId && groups.length > 0) {
      setGroupId(String(groups[0].id));
    }
  }, [groups, groupId]);

  const buildQuery = useCallback(
    (path: string, extraFilters?: Record<string, string>, customOffset?: number) => {
      const params = new URLSearchParams({
        group: groupId,
        offset: String(customOffset ?? offset),
        limit: "30",
      });
      if (extraFilters) {
        for (const [k, v] of Object.entries(extraFilters)) {
          if (v) params.set(k, v);
        }
      }
      return `clanbattle/${path}?${params.toString()}`;
    },
    [groupId, offset],
  );

  const loadSeqRef = useRef(0);

  const load = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!groupId.trim()) return;
      const reqId = ++loadSeqRef.current;
      if (!silent) {
        setLoading(true);
        setError("");
      }
      try {
        const activeFilters = view === "people" || view === "records" ? filters : undefined;
        const res = await apiRequest<any>(buildQuery(view, activeFilters), undefined, {
          forceRefresh,
          onMeta: setSnapshotMeta,
        });
        if (reqId !== loadSeqRef.current) return;
        setData(res);
        setError("");
        if (view === "settings" && res.settings) {
          setSettingsDraft({
            broadcast: Boolean(res.settings.broadcast),
            rankline: Boolean(res.settings.rankline),
          });
        }
        setRefreshedAt(
          new Date().toLocaleTimeString("zh-CN", {
            timeZone: "Asia/Shanghai",
            hour12: false,
          }),
        );
      } catch (err: any) {
        if (reqId !== loadSeqRef.current) return;
        if (!silent) {
          setError(err.message || "加载失败");
        }
      } finally {
        if (!silent && reqId === loadSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [groupId, view, filters, buildQuery],
  );

  useEffect(() => {
    load();
  }, [load]);

  useEffect(
    () =>
      onManagementEvent("snapshot", (ev) => {
        if (
          ev.modules.includes("clanbattle") &&
          view !== "settings" &&
          view !== "people" &&
          view !== "records"
        ) {
          load(false, true);
        }
      }),
    [load, view],
  );

  const handleGroupSwitch = (next: string) => {
    const clean = next.trim();
    if (!clean) return;
    setGroupId(clean);
    setOffset(0);
    setData(null);
  };

  const handleSaveSettings = async () => {
    if (!data?.settings) return;
    setSavingSettings(true);
    try {
      await apiRequest(buildQuery("settings"), {
        expected: data.settings,
        changes: settingsDraft,
      });
      message.success("群设置已保存");
      await load();
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSavingSettings(false);
    }
  };

  const openLinkModal = (row: any) => {
    setLinkRow(row);
    linkForm.setFieldsValue({
      identifier: data?.editable ? row.user_uuids?.[0] || data?.actor || "" : data?.actor || "",
      uid: /^[0-9]+$/.test(String(row.pcrid || "")) ? String(row.pcrid) : "",
    });
  };

  const handleLinkSubmit = async (values: { identifier: string; uid: string }) => {
    if (!data) return;
    setLinkSubmitting(true);
    try {
      const identifier = values.identifier.trim();
      const field = /^[0-9]+$/.test(identifier) ? "qq" : "user_uuid";
      const res = await apiRequest<{ message?: string }>(buildQuery("people/link"), {
        period_id: data.period_id,
        expected: data.version,
        [field]: identifier,
        uid: values.uid.trim(),
      });
      message.success(res.message || "关联已保存");
      setLinkRow(null);
      await load();
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setLinkSubmitting(false);
    }
  };

  const handleUnlink = async (uuid: string) => {
    if (!data) return;
    try {
      await apiRequest(buildQuery("people/link"), {
        period_id: data.period_id,
        expected: data.version,
        user_uuid: uuid,
        uid: null,
      });
      message.success("已解除关联");
      await load();
    } catch (err: any) {
      message.error(err.message);
    }
  };

  const handleDeleteQueue = async (entry: any) => {
    if (!data) return;
    try {
      await apiRequest(buildQuery("queues/delete"), {
        period_id: data.period_id,
        id: entry.id,
        kind: entry.kind,
        expected: entry.expected,
      });
      message.success("登记已清理");
      await load();
    } catch (err: any) {
      message.error(err.message);
    }
  };

  const openRecordDrawer = async (id: number) => {
    setRecordLoading(true);
    setCorrPreview(null);
    setCorrReason("");
    setRecordDetail({ loading: true, id });
    try {
      const details = await apiRequest<any>(buildQuery(`records/${id}`));
      const row = details.record;
      const flagMap: Record<number, string> = { 0: "full", 1: "tail", 0.5: "comp" };
      const initialFlag =
        row.manual_flag !== null
          ? flagMap[row.manual_flag] || "auto"
          : flagMap[row.flag] || "auto";
      setCorrFlag(initialFlag);
      setCorrSource(row.manual_source ? String(row.manual_source) : "");
      setRecordDetail(details);
    } catch (err: any) {
      message.error(err.message);
      setRecordDetail(null);
    } finally {
      setRecordLoading(false);
    }
  };

  const handlePreviewCorrection = async () => {
    if (!recordDetail?.record) return;
    if (!corrReason.trim()) {
      message.warning("请填写修正原因");
      return;
    }
    setCorrPreviewing(true);
    try {
      const preview = await apiRequest<any>(
        buildQuery(`records/${recordDetail.record.id}/preview`),
        {
          period_id: recordDetail.period_id,
          flag: corrFlag,
          source_id: corrFlag === "comp" && corrSource ? Number(corrSource) : null,
          reason: corrReason.trim(),
        },
      );
      setCorrPreview(preview);
    } catch (err: any) {
      setCorrPreview(null);
      message.error(err.message);
    } finally {
      setCorrPreviewing(false);
    }
  };

  const handleSaveCorrection = async () => {
    if (!recordDetail?.record || !corrPreview) return;
    setCorrSaving(true);
    try {
      await apiRequest(buildQuery(`records/${recordDetail.record.id}/save`), {
        period_id: recordDetail.period_id,
        flag: corrFlag,
        source_id: corrFlag === "comp" && corrSource ? Number(corrSource) : null,
        reason: corrReason.trim(),
        expected: corrPreview.version,
      });
      message.success("修正已保存，相关刀型与补偿库存已重算");
      setRecordDetail(null);
      setCorrPreview(null);
      await load();
    } catch (err: any) {
      message.error(err.message);
      setCorrPreview(null);
    } finally {
      setCorrSaving(false);
    }
  };

  const renderReportCell = (value: any) => {
    if (value === null || value === undefined) return "—";
    if (typeof value !== "object") return <span style={{ whiteSpace: "pre-line" }}>{String(value)}</span>;
    if (value.type === "knife") {
      const darkTinted = isDark && Boolean(value.background);
      return (
        <div style={{ textAlign: "center", minWidth: 64 }}>
          <div
            style={{
              fontWeight: 700,
              fontSize: 16,
              borderRadius: 6,
              padding: "3px 6px",
              color: darkTinted
                ? `color-mix(in srgb, ${value.color || "#8cb4ff"} 75%, #ffffff)`
                : value.color,
              background: darkTinted
                ? `color-mix(in srgb, ${value.color || "#4c7df0"} 18%, transparent)`
                : value.background || "transparent",
              border: darkTinted
                ? `1px solid color-mix(in srgb, ${value.color || "#4c7df0"} 42%, transparent)`
                : undefined,
            }}
          >
            {value.text}
          </div>
          {value.detail ? (
            <Text type="secondary" style={{ fontSize: 11 }}>
              {value.detail}
            </Text>
          ) : null}
        </div>
      );
    }
    if (value.type === "tags") {
      return (
        <Space wrap size={[4, 4]}>
          {(value.items || []).map((name: string, i: number) => (
            <Tag
              key={`${name}-${i}`}
              style={{
                color: value.filled ? "#fff" : value.color,
                background: value.filled ? value.color : "transparent",
                borderColor: value.color,
              }}
            >
              {name}
            </Tag>
          ))}
        </Space>
      );
    }
    if (value.type === "hp") {
      const pct = Math.max(0, Math.min(100, Math.round((value.ratio || 0) * 100)));
      return (
        <div style={{ minWidth: 160 }}>
          <Text strong style={{ fontSize: 13 }}>
            {value.label}
          </Text>
          <Progress
            percent={pct}
            showInfo={false}
            size="small"
            strokeColor={value.color}
            style={{ margin: "2px 0" }}
          />
          <Text type="secondary" style={{ fontSize: 11 }}>
            {value.caption}
          </Text>
        </div>
      );
    }
    return String(value);
  };

  const renderDailyView = () => {
    const report = data?.report;
    const players: DailyPlayer[] | null = Array.isArray(report?.players) ? report.players : null;
    if (!report || !players) return renderReportView();

    const rosterPlayers = players.filter((p) => p.in_roster);
    const totalQuota = rosterPlayers.length * 3;
    const totalKnives = Math.round(
      rosterPlayers.reduce((acc, p) => acc + (Number.isFinite(p.knife) ? p.knife : 0), 0) * 10,
    ) / 10;
    const fullTotal = players.reduce((acc, p) => acc + (p.full || 0), 0);
    const tailTotal = players.reduce((acc, p) => acc + (p.tail || 0), 0);
    const compTotal = players.reduce((acc, p) => acc + (p.comp || 0), 0);
    const zeroCount = rosterPlayers.filter((p) => p.attacks.length === 0).length;
    const doneCount = rosterPlayers.filter((p) => p.status_group === "3刀").length;
    const unfinishedCount = rosterPlayers.filter(
      (p) => p.attacks.length === 0 || p.remaining > 0 || (p.knife < 3 && p.status_group !== "待核验"),
    ).length;

    const bossAttackCounts: Record<number, number> = { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 };
    for (const p of players) {
      for (const a of p.attacks) {
        if (a.boss && bossAttackCounts[a.boss] !== undefined) {
          bossAttackCounts[a.boss] += 1;
        }
      }
    }

    const needle = dailySearch.trim().toLowerCase();
    const filtered = players.filter((p) => {
      if (needle && !`${p.name} ${p.pcrid}`.toLowerCase().includes(needle)) {
        return false;
      }
      if (dailyProgress === "unfinished") {
        const isUnfinished =
          p.attacks.length === 0 || p.remaining > 0 || (p.knife < 3 && p.status_group !== "待核验");
        if (!isUnfinished) return false;
      } else if (dailyProgress === "zero") {
        if (p.attacks.length > 0) return false;
      } else if (dailyProgress === "partial") {
        if (p.attacks.length === 0 || p.status_group === "3刀" || p.status_group === "待核验") {
          return false;
        }
      } else if (dailyProgress === "done") {
        if (p.status_group !== "3刀") return false;
      } else if (dailyProgress === "pending") {
        if (!(p.pending > 0 || p.knife_pending || p.status_group === "待核验")) return false;
      }

      if (dailyBosses.length > 0) {
        if (dailyBossMatch === "hit") {
          if (!dailyBosses.some((b) => p.bosses.includes(b))) return false;
        } else if (!dailyBosses.every((b) => !p.bosses.includes(b))) {
          return false;
        }
      }

      if (dailyKind === "full" && p.full <= 0) return false;
      if (dailyKind === "tail" && p.tail <= 0) return false;
      if (dailyKind === "comp" && p.comp <= 0) return false;

      return true;
    });

    const toggleQuickBoss = (boss: number) => {
      setDailyBossMatch("hit");
      setDailyBosses((prev) =>
        prev.length === 1 && prev[0] === boss ? [] : [boss],
      );
      if (dailyMode !== "detail") setDailyMode("detail");
    };

    const handleCopyFiltered = async () => {
      if (!filtered.length) {
        message.info("当前筛选结果为空");
        return;
      }
      const lines = filtered.map((p) => {
        const remText =
          p.attacks.length === 0
            ? "未出刀"
            : p.remaining > 0
              ? `剩${p.remaining}刀`
              : p.knife_label;
        const bossText = p.bosses.length ? ` [${p.bosses.map((b) => `${b}王`).join("/")}]` : "";
        return `${p.name}（${remText}${bossText}）`;
      });
      const text = `今日出刀筛选（${filtered.length}人）：${lines.join("、")}`;
      try {
        await navigator.clipboard.writeText(text);
        message.success(`已复制 ${filtered.length} 人名单`);
      } catch {
        message.warning("浏览器禁止自动复制，请手动选择复制");
      }
    };

    const hasActiveFilters =
      dailyProgress !== "all" ||
      dailyBosses.length > 0 ||
      Boolean(dailyKind) ||
      Boolean(needle);

    const knifeTagColor = (p: DailyPlayer) => {
      if (p.status_group === "3刀") return "success";
      if (p.status_group === "待核验" || p.knife_pending) return "warning";
      if (p.attacks.length === 0) return "default";
      if (p.knife >= 2) return "cyan";
      if (p.knife >= 1) return "orange";
      return "magenta";
    };

    return (
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        {report.metadata ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            {report.metadata}
          </Text>
        ) : null}

        <Row gutter={[12, 12]}>
          <Col xs={12} sm={8} lg={6}>
            <Card size="small">
              <Statistic
                title="今日出刀进度"
                value={totalKnives}
                suffix={totalQuota > 0 ? `/ ${totalQuota} 刀` : "刀"}
              />
              <Text type="secondary" style={{ fontSize: 11 }}>
                完整 {fullTotal} · 尾刀 {tailTotal} · 补偿 {compTotal}
              </Text>
            </Card>
          </Col>
          <Col xs={12} sm={8} lg={6}>
            <Card
              size="small"
              hoverable
              onClick={() => {
                setDailyProgress((cur) => (cur === "unfinished" ? "all" : "unfinished"));
                setDailyMode("detail");
              }}
            >
              <Statistic
                title="未出满人数"
                value={unfinishedCount}
                suffix="人"
                valueStyle={unfinishedCount > 0 ? { color: "#fa8c16" } : undefined}
              />
              <Text type="secondary" style={{ fontSize: 11 }}>
                其中 0 刀未出 {zeroCount} 人（点击筛选）
              </Text>
            </Card>
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <Card
              size="small"
              hoverable
              onClick={() => {
                setDailyProgress((cur) => (cur === "done" ? "all" : "done"));
                setDailyMode("detail");
              }}
            >
              <Statistic
                title="已满 3 刀"
                value={doneCount}
                suffix="人"
                valueStyle={{ color: "#10a976" }}
              />
              <Text type="secondary" style={{ fontSize: 11 }}>
                名册共 {rosterPlayers.length} 人
              </Text>
            </Card>
          </Col>
          <Col xs={24} lg={8}>
            <Card size="small" style={{ height: "100%" }}>
              <div style={{ marginBottom: 8 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  各王今日出刀数（点击快捷筛选）
                </Text>
              </div>
              <Space wrap size={[6, 6]}>
                {[1, 2, 3, 4, 5].map((b) => {
                  const selected = dailyBossMatch === "hit" && dailyBosses.includes(b);
                  return (
                    <Tag
                      key={b}
                      color={selected ? BOSS_TAG_COLORS[b] : undefined}
                      style={{ cursor: "pointer", marginInlineEnd: 0 }}
                      onClick={() => toggleQuickBoss(b)}
                    >
                      {b}王 · {bossAttackCounts[b]}刀
                    </Tag>
                  );
                })}
              </Space>
            </Card>
          </Col>
        </Row>

        {report.note ? <Alert type="info" showIcon message={report.note} /> : null}

        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 10,
          }}
        >
          <Segmented
            value={dailyMode}
            onChange={(v) => setDailyMode(v as "detail" | "summary")}
            options={[
              { label: `排刀明细（${filtered.length}/${players.length}）`, value: "detail" },
              { label: "刀数分布总览", value: "summary" },
            ]}
          />

          {dailyMode === "detail" ? (
            <Space wrap size={8}>
              <Button size="small" icon={<CopyOutlined />} onClick={handleCopyFiltered}>
                复制当前名单
              </Button>
              {hasActiveFilters ? (
                <Button
                  size="small"
                  onClick={() => {
                    setDailyProgress("all");
                    setDailyBosses([]);
                    setDailyBossMatch("hit");
                    setDailyKind("");
                    setDailySearch("");
                  }}
                >
                  清空筛选
                </Button>
              ) : null}
            </Space>
          ) : null}
        </div>

        {dailyMode === "summary" ? (
          renderReportView()
        ) : (
          <Space direction="vertical" size={12} style={{ width: "100%" }}>
            <Space wrap size={[8, 8]} style={{ width: "100%" }}>
              <Select
                style={{ width: 170 }}
                value={dailyProgress}
                onChange={setDailyProgress}
                options={[
                  { value: "all", label: "全部出刀进度" },
                  { value: "unfinished", label: `未出满（${unfinishedCount}人）` },
                  { value: "zero", label: `今日未出刀（${zeroCount}人）` },
                  { value: "partial", label: "部分出刀（0.5~2.5刀）" },
                  { value: "done", label: `已出满 3 刀（${doneCount}人）` },
                  { value: "pending", label: "存在待核验" },
                ]}
              />
              <Space.Compact>
                <Select
                  style={{ width: 112 }}
                  value={dailyBossMatch}
                  onChange={(v) => setDailyBossMatch(v)}
                  options={[
                    { value: "hit", label: "出过所选王" },
                    { value: "miss", label: "未出所选王" },
                  ]}
                />
                <Select
                  mode="multiple"
                  allowClear
                  style={{ minWidth: 180, maxWidth: 280 }}
                  placeholder="按 Boss 筛选（1~5王）"
                  value={dailyBosses}
                  onChange={setDailyBosses}
                  options={[1, 2, 3, 4, 5].map((b) => ({
                    value: b,
                    label: `${b}王 (${bossAttackCounts[b]}刀)`,
                  }))}
                />
              </Space.Compact>
              <Select
                allowClear
                style={{ width: 130 }}
                placeholder="全部刀型"
                value={dailyKind || undefined}
                onChange={(v) => setDailyKind(v || "")}
                options={[
                  { value: "full", label: "含完整刀" },
                  { value: "tail", label: "含尾刀" },
                  { value: "comp", label: "含补偿刀" },
                ]}
              />
              <Input
                allowClear
                style={{ width: 200 }}
                prefix={<SearchOutlined />}
                placeholder="搜成员名 / 游戏ID"
                value={dailySearch}
                onChange={(e) => setDailySearch(e.target.value)}
              />
            </Space>

            <Table<DailyPlayer>
              size="small"
              rowKey="pcrid"
              pagination={false}
              scroll={{ x: "max-content" }}
              dataSource={filtered}
              locale={{ emptyText: "没有符合筛选条件的成员" }}
              columns={[
                {
                  title: "成员",
                  key: "name",
                  width: 170,
                  render: (_, p) => (
                    <div>
                      <Space size={4} wrap>
                        <Text strong>{p.name}</Text>
                        {!p.in_roster ? <Tag color="default">名册外</Tag> : null}
                        {p.pending > 0 || p.knife_pending ? <Tag color="warning">待核验</Tag> : null}
                      </Space>
                      <div>
                        <Text type="secondary" className="dr-mono" style={{ fontSize: 11 }}>
                          {p.pcrid}
                        </Text>
                      </div>
                    </div>
                  ),
                },
                {
                  title: "今日刀数",
                  key: "knife",
                  width: 120,
                  sorter: (a, b) => a.knife - b.knife,
                  render: (_, p) => (
                    <Space direction="vertical" size={2}>
                      <Tag color={knifeTagColor(p)} style={{ marginInlineEnd: 0 }}>
                        {p.knife_label}
                      </Tag>
                      {p.remaining > 0 ? (
                        <Text type="secondary" style={{ fontSize: 11 }}>
                          剩 {p.remaining} 刀
                        </Text>
                      ) : null}
                    </Space>
                  ),
                },
                {
                  title: "已出 Boss",
                  key: "bosses",
                  width: 140,
                  render: (_, p) =>
                    p.bosses.length ? (
                      <Space wrap size={[4, 4]}>
                        {p.bosses.map((b) => (
                          <Tag
                            key={b}
                            color={BOSS_TAG_COLORS[b] || "default"}
                            style={{ marginInlineEnd: 0, cursor: "pointer" }}
                            onClick={() => toggleQuickBoss(b)}
                          >
                            {b}王
                          </Tag>
                        ))}
                      </Space>
                    ) : (
                      <Text type="secondary">未出刀</Text>
                    ),
                },
                {
                  title: "今日出刀明细（按时间）",
                  key: "attacks",
                  render: (_, p) =>
                    p.attacks.length ? (
                      <Space wrap size={[6, 6]}>
                        {p.attacks.map((a, idx) => {
                          const flagColor =
                            a.flag === 0
                              ? "green"
                              : a.flag === 1
                                ? "orange"
                                : a.flag === 0.5
                                  ? "purple"
                                  : "default";
                          const flagShort =
                            a.flag === 0
                              ? "完整"
                              : a.flag === 1
                                ? "尾刀"
                                : a.flag === 0.5
                                  ? "补偿"
                                  : "待核";
                          const dmgText = formatDamageWan(a.damage);
                          const tip = [
                            a.lap ? `${a.lap}周目` : "",
                            a.boss ? `${a.boss}王` : "",
                            KIND_TEXT(a.flag),
                            `伤害 ${formatNumber(a.damage)}`,
                            a.killed ? "击杀" : "",
                            a.remain_time ? `余${a.remain_time}s` : "",
                            a.time_text ? `时间 ${a.time_text}` : "",
                          ]
                            .filter(Boolean)
                            .join(" · ");
                          return (
                            <Tooltip key={`${a.id ?? idx}-${a.time}`} title={tip}>
                              <Tag color={flagColor} style={{ marginInlineEnd: 0 }}>
                                {a.lap ? `${a.lap}周 ` : ""}
                                {a.boss ? `${a.boss}王` : "?王"} · {flagShort}
                                {a.killed ? "(杀)" : ""} · {dmgText}
                                {a.time_text ? ` · ${a.time_text}` : ""}
                              </Tag>
                            </Tooltip>
                          );
                        })}
                      </Space>
                    ) : (
                      <Text type="secondary">今日暂无出刀记录</Text>
                    ),
                },
                {
                  title: "今日总伤",
                  dataIndex: "total_damage",
                  width: 110,
                  sorter: (a, b) => a.total_damage - b.total_damage,
                  render: (v: number) =>
                    v > 0 ? (
                      <Tooltip title={formatNumber(v)}>
                        <Text strong>{formatDamageWan(v)}</Text>
                      </Tooltip>
                    ) : (
                      <Text type="secondary">—</Text>
                    ),
                },
                {
                  title: "备注",
                  key: "notes",
                  width: 160,
                  render: (_, p) =>
                    p.notes.length ? (
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {p.notes.join("；")}
                      </Text>
                    ) : (
                      "—"
                    ),
                },
              ]}
            />
          </Space>
        )}
      </Space>
    );
  };

  const renderReportView = () => {
    const report = data?.report;
    if (!report) return <Empty description="暂无数据" />;
    return (
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        {report.cards?.length ? (
          <Row gutter={[12, 12]}>
            {report.cards.map(([val, label]: [any, string], idx: number) => (
              <Col xs={12} sm={8} md={6} lg={4} key={idx}>
                <Card size="small">
                  <Statistic title={label} value={val} />
                </Card>
              </Col>
            ))}
          </Row>
        ) : null}

        {report.columns ? (
          <Row gutter={[12, 12]}>
            {report.columns.map((col: any, idx: number) => (
              <Col xs={24} sm={12} lg={8} xl={4} key={idx} style={{ flex: "1 0 210px" }}>
                <Card
                  size="small"
                  title={col.title}
                  extra={
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {col.subtitle}
                    </Text>
                  }
                >
                  {col.groups?.length ? (
                    <Space direction="vertical" size={8} style={{ width: "100%" }}>
                      {col.groups.map((grp: any, gi: number) => (
                        <Card
                          key={gi}
                          size="small"
                          style={{
                            borderLeft: `3px solid ${
                              ["#2b5ce6", "#4d78e8", "#7497ec", "#9db6f0"][gi] || "#2b5ce6"
                            }`,
                          }}
                        >
                          <div
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              marginBottom: 6,
                              fontWeight: 600,
                            }}
                          >
                            <span>{grp.range}</span>
                            <Text type="secondary">{grp.count}人</Text>
                          </div>
                          {(grp.members || []).map(([name, cnt]: [string, number], mi: number) => (
                            <div
                              key={mi}
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                fontSize: 12,
                                padding: "2px 0",
                              }}
                            >
                              <span>{name}</span>
                              <Text type="secondary">{cnt}刀</Text>
                            </div>
                          ))}
                        </Card>
                      ))}
                    </Space>
                  ) : (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无样本" />
                  )}
                </Card>
              </Col>
            ))}
          </Row>
        ) : null}

        {report.note ? (
          <Alert
            type={/极验|验证码/.test(String(report.note)) ? "warning" : "info"}
            showIcon
            message={report.note}
            action={
              /极验|验证码/.test(String(report.note)) &&
              (profile.modules || []).includes("selfservice") ? (
                <Button
                  size="small"
                  type="primary"
                  href="/manage/selfservice/?tab=priconne"
                >
                  前往个人工具提交验证码
                </Button>
              ) : undefined
            }
          />
        ) : null}

        {(report.sections || []).map(
          ([title, cols, rows]: [string, string[], any[][]], sIdx: number) => (
            <Card key={sIdx} size="small" title={title || undefined}>
              <Table
                size="small"
                pagination={false}
                scroll={{ x: "max-content" }}
                rowKey={(_, idx) => `${sIdx}-${idx}`}
                columns={cols.map((colTitle, ci) => ({
                  title: colTitle,
                  key: `c-${ci}`,
                  render: (_: any, row: any[]) => renderReportCell(row[ci]),
                }))}
                dataSource={rows || []}
                locale={{ emptyText: "暂无记录" }}
              />
            </Card>
          ),
        )}

        {view === "queues" && data?.editable && Array.isArray(data?.items) && data.items.length > 0 ? (
          <Card size="small" title="队列清理（管理员）">
            <Table<any>
              size="small"
              pagination={false}
              scroll={{ x: "max-content" }}
              rowKey={(item) => `${item.kind}-${item.id}`}
              dataSource={data.items}
              columns={[
                {
                  title: "类型",
                  dataIndex: "kind",
                  render: (kind: string) => (
                    <Tag color={kind === "tree" ? "orange" : kind === "subscribe" ? "purple" : "blue"}>
                      {kind === "tree" ? "挂树" : kind === "subscribe" ? "预约" : "申请"}
                    </Tag>
                  ),
                },
                {
                  title: "目标",
                  render: (_, item) =>
                    `${item.boss}王${item.kind === "subscribe" && item.value ? ` · ${item.value}周目` : ""}`,
                },
                {
                  title: "成员",
                  dataIndex: "display_name",
                  render: (v: string, item: any) => v || item.name || item.qq || "—",
                },
                {
                  title: "留言 / 状态",
                  render: (_, item) =>
                    [item.description || item.text, item.status].filter(Boolean).join(" · ") || "—",
                },
                {
                  title: "操作",
                  key: "action",
                  render: (_, item) => (
                    <Popconfirm
                      title="确认清理这条登记？"
                      onConfirm={() => handleDeleteQueue(item)}
                      okText="清理"
                      cancelText="取消"
                    >
                      <Button size="small" danger>
                        清理
                      </Button>
                    </Popconfirm>
                  ),
                },
              ]}
            />
          </Card>
        ) : null}
      </Space>
    );
  };

  const renderPeopleView = () => {
    const items = data?.items || [];
    return (
      <Space direction="vertical" size={14} style={{ width: "100%" }}>
        <Card size="small">
          <Space wrap>
            <Input
              allowClear
              placeholder="搜索成员名 / ID"
              prefix={<SearchOutlined />}
              style={{ width: 200 }}
              value={filters.q || ""}
              onChange={(e) => setFilters((f) => ({ ...f, q: e.target.value }))}
              onPressEnter={() => {
                setOffset(0);
                load();
              }}
            />
            <Select
              style={{ width: 160 }}
              value={filters.state || ""}
              onChange={(val) => {
                setOffset(0);
                setFilters((f) => ({ ...f, state: val }));
              }}
              options={[
                { value: "", label: "全部成员状态" },
                { value: "unbound", label: "未绑定" },
                { value: "invalid", label: "失效关联" },
                { value: "conflict", label: "关联冲突" },
                { value: "pending", label: "刀型待核验" },
                { value: "queue", label: "有登记" },
              ]}
            />
            <Button
              type="primary"
              onClick={() => {
                setOffset(0);
                load();
              }}
            >
              筛选
            </Button>
            <Text type="secondary">
              第 {data?.period_id ?? "—"} 期 · 共 {data?.total ?? 0} 条（关联维护不会改变游戏名册）
            </Text>
          </Space>
        </Card>

        <Table
          size="small"
          scroll={{ x: "max-content" }}
          pagination={false}
          rowKey={(r, i) => `${r.pcrid || "row"}-${i}`}
          dataSource={items}
          columns={[
            {
              title: "成员 / 游戏 ID",
              key: "name",
              render: (_, row) => (
                <div>
                  <Text strong>{row.name}</Text>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {row.pcrid}
                    </Text>
                  </div>
                </div>
              ),
            },
            {
              title: "成员关联",
              key: "state",
              render: (_, row) => {
                const st = STATE_LABELS[row.state] || { text: row.state, color: "default" };
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color={st.color}>{st.text}</Tag>
                    {row.display_name && row.display_name !== row.name ? (
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {row.display_name}
                      </Text>
                    ) : null}
                    {(row.user_uuids || []).map((id: string) => (
                      <Text key={id} type="secondary" className="dr-mono" style={{ fontSize: 11 }}>
                        {id}
                      </Text>
                    ))}
                    {(row.qq || []).map((qq: string) => (
                      <Text key={qq} type="secondary" style={{ fontSize: 12 }}>
                        QQ {qq}
                      </Text>
                    ))}
                  </Space>
                );
              },
            },
            {
              title: "今日折算 / 补偿",
              key: "daily",
              render: (_, row) => (
                <Space direction="vertical" size={2}>
                  <Text strong>{row.knife_label}</Text>
                  {row.normal_starts ? (
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      普通挑战{" "}
                      {row.normal_starts[0] === row.normal_starts[1]
                        ? row.normal_starts[0]
                        : `${row.normal_starts[0]}～${row.normal_starts[1]}`}
                      /3
                    </Text>
                  ) : null}
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {(row.inventory || []).filter((v: string) => v !== "—").join("；") || "—"}
                  </Text>
                </Space>
              ),
            },
            {
              title: "当前登记",
              key: "regs",
              render: (_, row) =>
                row.registrations?.length ? (
                  <Space direction="vertical" size={6}>
                    {row.registrations.map((entry: any) => (
                      <Space key={`${entry.kind}-${entry.id}`} size={6} wrap>
                        <Tag color="blue">
                          {entry.boss}王 ·{" "}
                          {({ apply: "申请", tree: "挂树", subscribe: "预约" } as any)[
                            entry.kind
                          ] || entry.kind}
                        </Tag>
                        <Text style={{ fontSize: 12 }}>
                          {[entry.display_name, entry.description || entry.text || "无留言", entry.status]
                            .filter(Boolean)
                            .join(" · ")}
                        </Text>
                        {data?.editable ? (
                          <Popconfirm
                            title={`清理 ${row.name} 的 ${entry.boss}王登记？`}
                            onConfirm={() => handleDeleteQueue(entry)}
                          >
                            <Button size="small" danger type="link">
                              清理
                            </Button>
                          </Popconfirm>
                        ) : null}
                      </Space>
                    ))}
                  </Space>
                ) : (
                  "—"
                ),
            },
            {
              title: "操作",
              key: "ops",
              render: (_, row) => {
                const canLink =
                  ((row.user_uuids || []).length > 0 ||
                    (row.state === "unbound" && row.pcrid !== "—")) &&
                  (data?.editable ||
                    row.state === "unbound" ||
                    (row.user_uuids || []).includes(data?.actor));
                return (
                  <Space wrap size={4}>
                    {canLink ? (
                      <Button size="small" onClick={() => openLinkModal(row)}>
                        关联
                      </Button>
                    ) : null}
                    {(row.user_uuids || []).map((uuid: string) =>
                      data?.editable || uuid === data?.actor ? (
                        <Popconfirm
                          key={uuid}
                          title={`解除 ${row.name} ↔ ${uuid} 关联？`}
                          onConfirm={() => handleUnlink(uuid)}
                        >
                          <Button size="small" danger>
                            解绑
                          </Button>
                        </Popconfirm>
                      ) : null,
                    )}
                    {/^[0-9]+$/.test(String(row.pcrid || "")) ? (
                      <Button
                        size="small"
                        type="link"
                        onClick={() => {
                          setView("records");
                          setOffset(0);
                          setFilters({ pcrid: String(row.pcrid) });
                        }}
                      >
                        查看出刀
                      </Button>
                    ) : null}
                  </Space>
                );
              },
            },
          ]}
        />
      </Space>
    );
  };

  const renderRecordsView = () => {
    const items = data?.items || [];
    return (
      <Space direction="vertical" size={14} style={{ width: "100%" }}>
        <Card size="small">
          <Space wrap>
            <Input
              allowClear
              placeholder="搜索成员"
              style={{ width: 150 }}
              value={filters.q || ""}
              onChange={(e) => setFilters((f) => ({ ...f, q: e.target.value }))}
            />
            <Input
              allowClear
              placeholder="游戏 ID"
              style={{ width: 140 }}
              value={filters.pcrid || ""}
              onChange={(e) => setFilters((f) => ({ ...f, pcrid: e.target.value }))}
            />
            <Select
              style={{ width: 120 }}
              value={filters.day || ""}
              onChange={(v) => setFilters((f) => ({ ...f, day: v }))}
              options={[
                { value: "", label: "全部活动日" },
                ...[1, 2, 3, 4, 5].map((d) => ({ value: String(d), label: `第${d}天` })),
              ]}
            />
            <Select
              style={{ width: 110 }}
              value={filters.boss || ""}
              onChange={(v) => setFilters((f) => ({ ...f, boss: v }))}
              options={[
                { value: "", label: "全部王" },
                ...[1, 2, 3, 4, 5].map((b) => ({ value: String(b), label: `${b}王` })),
              ]}
            />
            <Select
              style={{ width: 130 }}
              value={filters.kind || ""}
              onChange={(v) => setFilters((f) => ({ ...f, kind: v }))}
              options={[
                { value: "", label: "全部刀型" },
                { value: "pending", label: "待核验" },
                { value: "manual", label: "人工修正" },
                { value: "full", label: "完整刀" },
                { value: "tail", label: "尾刀" },
                { value: "comp", label: "补偿刀" },
              ]}
            />
            <Button
              type="primary"
              onClick={() => {
                setOffset(0);
                load();
              }}
            >
              筛选
            </Button>
          </Space>
        </Card>

        <Table<any>
          size="small"
          scroll={{ x: "max-content" }}
          pagination={false}
          rowKey="id"
          dataSource={items}
          columns={[
            {
              title: "记录 / 结算时间",
              key: "id",
              render: (_, row) => (
                <div>
                  <Text strong>#{row.id}</Text>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {row.time_text}
                    </Text>
                  </div>
                </div>
              ),
            },
            {
              title: "成员 / 目标",
              key: "member",
              render: (_, row) => (
                <div>
                  <Text strong>{row.name}</Text>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {row.lap}周目 {row.boss}王
                    </Text>
                  </div>
                </div>
              ),
            },
            {
              title: "原始刀伤",
              dataIndex: "damage",
              render: (v) => formatNumber(v),
            },
            {
              title: "起始 / 实际时长",
              key: "time",
              render: (_, row) =>
                row.remain_time > 0 ? `${row.remain_time}s / ${row.battle_time}s` : "未采集",
            },
            {
              title: "刀型",
              key: "flag",
              render: (_, row) => (
                <div>
                  <Tag color={row.flag === 0 ? "blue" : row.flag === 1 ? "orange" : "purple"}>
                    {KIND_TEXT(row.flag)}
                  </Tag>
                  <div>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      原始：{KIND_TEXT(row.raw_flag)}
                    </Text>
                  </div>
                </div>
              ),
            },
            {
              title: "核验状态",
              key: "status",
              render: (_, row) =>
                row.manual_flag !== null ? (
                  <Tag color="geekblue">人工修正{row.pending ? " · 待核验" : ""}</Tag>
                ) : row.pending ? (
                  <Tag color="warning">待核验</Tag>
                ) : (
                  <Tag color="success">已识别</Tag>
                ),
            },
            {
              title: "操作",
              key: "action",
              render: (_, row) => (
                <Button size="small" onClick={() => openRecordDrawer(row.id)}>
                  {data?.editable ? "核对 / 纠正" : "详情"}
                </Button>
              ),
            },
          ]}
        />
      </Space>
    );
  };

  const renderSettingsView = () => (
    <Card
      title={
        <Space>
          <SettingOutlined />
          <span>群播报与订阅设置</span>
        </Space>
      }
      style={{ maxWidth: 640 }}
    >
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Alert
          type="info"
          showIcon
          message="关闭普通播报仍会继续采集数据；监控群默认接收期末档线提醒。"
        />
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <div style={{ minWidth: 0 }}>
            <Text strong>普通监控播报</Text>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>
                结算与常规排名消息
              </Text>
            </div>
          </div>
          <Switch
            disabled={!data?.editable}
            checked={settingsDraft.broadcast}
            onChange={(checked) => setSettingsDraft((s) => ({ ...s, broadcast: checked }))}
          />
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <div style={{ minWidth: 0 }}>
            <Text strong>期末档线订阅</Text>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>
                当期最后一天 23:55 推送
              </Text>
            </div>
          </div>
          <Switch
            disabled={!data?.editable}
            checked={settingsDraft.rankline}
            onChange={(checked) => setSettingsDraft((s) => ({ ...s, rankline: checked }))}
          />
        </div>
        <Button
          type="primary"
          disabled={!data?.editable}
          loading={savingSettings}
          onClick={handleSaveSettings}
        >
          保存设置
        </Button>
      </Space>
    </Card>
  );

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Card size="small">
        <Space wrap style={{ width: "100%", justifyContent: "space-between" }}>
          <Space wrap align="center">
            <TeamOutlined />
            <Select
              style={{ minWidth: 220, maxWidth: "100%" }}
              loading={groupsLoading}
              showSearch
              optionFilterProp="searchText"
              value={groups.some((g) => String(g.id) === groupId) ? groupId : undefined}
              placeholder={
                groups.length > 0 ? "选择已授权的公会群" : "暂未发现有权限的公会群"
              }
              notFoundContent="未找到有权限的公会群"
              onChange={(val) => {
                setShowManualInput(false);
                handleGroupSwitch(String(val));
              }}
              options={groups.map((g) => {
                const rawDisplay = g.label || g.name || String(g.id);
                const dirName = directory.groupName(g.id, g.legacy_group, g.group_openid);
                const display =
                  dirName && isPlaceholderGroupName(rawDisplay, g.id) ? dirName : rawDisplay;
                const sub = formatGroupSubtext(g);
                return {
                  value: String(g.id),
                  label: display,
                  searchText: `${display} ${dirName} ${g.id} ${g.group_openid || ""} ${g.legacy_group || ""}`,
                  sub,
                  adapter: g.adapter,
                  editable: g.editable,
                };
              })}
              optionRender={(option) => (
                <div style={{ padding: "2px 0" }}>
                  <Space size={6}>
                    <Text strong>{option.data.label}</Text>
                    {option.data.adapter === "qq" ? (
                      <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
                        官方群
                      </Tag>
                    ) : null}
                    {option.data.editable ? (
                      <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                        可管理
                      </Tag>
                    ) : null}
                  </Space>
                  {option.data.sub ? (
                    <div>
                      <Text type="secondary" style={{ fontSize: 11 }}>
                        {option.data.sub}
                      </Text>
                    </div>
                  ) : null}
                </div>
              )}
            />
            {canManualOverride ? (
              showManualInput ? (
                <Space.Compact>
                  <Input
                    style={{ width: 240, maxWidth: "100%" }}
                    placeholder="群号 / 群 UUID / 官方群 OpenID"
                    value={manualGroup}
                    onChange={(e) => setManualGroup(e.target.value)}
                    onPressEnter={() => handleGroupSwitch(manualGroup)}
                  />
                  <Button type="primary" onClick={() => handleGroupSwitch(manualGroup)}>
                    切换
                  </Button>
                  <Button onClick={() => setShowManualInput(false)}>收起</Button>
                </Space.Compact>
              ) : (
                <Button
                  type="link"
                  size="small"
                  onClick={() => {
                    setManualGroup(groupId);
                    setShowManualInput(true);
                  }}
                >
                  手动指定群标识
                </Button>
              )
            ) : null}
          </Space>

          <Space>
            {data ? (
              <Tag color={data.editable ? "blue" : "default"}>
                {data.editable
                  ? "群管理权限"
                  : view === "people"
                    ? "成员 · 自助登记"
                    : "成员 · 只读"}
              </Tag>
            ) : null}
            <SnapshotStatusTag meta={snapshotMeta} />
            {!snapshotMeta?.source && refreshedAt ? (
              <Badge status="success" text={`已刷新 ${refreshedAt}`} />
            ) : null}
            <Button
              icon={<ReloadOutlined />}
              loading={loading || groupsLoading}
              onClick={() => {
                loadGroups(true);
                load(true);
              }}
            >
              刷新
            </Button>
          </Space>
        </Space>
      </Card>

      {!groupId ? (
        <Card>
          <Empty description="暂未发现有权限的公会群，请先在对应群内启用会战或联系管理员授权" />
        </Card>
      ) : (
        <Card>
          <Tabs
            activeKey={view}
            onChange={(key) => {
              setView(key as ClanView);
              setOffset(0);
              setFilters({});
            }}
            items={CLAN_TABS.map((t) => ({ key: t.key, label: t.label }))}
          />

          {error ? (
            <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />
          ) : null}

          <Spin delay={180} spinning={loading && !data}>
            {view === "settings"
              ? renderSettingsView()
              : view === "people"
                ? renderPeopleView()
                : view === "records"
                  ? renderRecordsView()
                  : view === "daily"
                    ? renderDailyView()
                    : renderReportView()}
          </Spin>

          {(view === "people" || view === "records") && data?.total > 30 ? (
            <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 16 }}>
              <Pagination
                current={Math.floor(offset / 30) + 1}
                pageSize={30}
                total={data.total}
                showSizeChanger={false}
                onChange={(page) => setOffset((page - 1) * 30)}
              />
            </div>
          ) : null}
        </Card>
      )}

      <Modal
        title="关联会战成员"
        open={Boolean(linkRow)}
        onCancel={() => setLinkRow(null)}
        onOk={() => linkForm.submit()}
        confirmLoading={linkSubmitting}
        okText="保存关联"
      >
        <Form form={linkForm} layout="vertical" onFinish={handleLinkSubmit}>
          <Form.Item
            label="用户 UUID 或 QQ 号"
            name="identifier"
            rules={[{ required: true, message: "请输入用户 UUID 或 QQ 号" }]}
          >
            <Input readOnly={!data?.editable} maxLength={36} />
          </Form.Item>
          <Form.Item
            label="游戏 ID"
            name="uid"
            rules={[{ required: true, message: "请输入游戏 ID" }]}
          >
            <Input
              readOnly={Boolean(linkRow && /^[0-9]+$/.test(String(linkRow.pcrid || "")))}
              maxLength={20}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={
          recordDetail?.record
            ? `出刀核对 · #${recordDetail.record.id} · ${recordDetail.record.name}`
            : "出刀详情"
        }
        open={Boolean(recordDetail)}
        onClose={() => {
          setRecordDetail(null);
          setCorrPreview(null);
        }}
        width={760}
        styles={{ wrapper: { maxWidth: "100vw" } }}
      >
        <Spin spinning={recordLoading}>
          {recordDetail?.record ? (
            <Space direction="vertical" size={16} style={{ width: "100%" }}>
              <Descriptions size="small" column={{ xs: 1, sm: 2 }} bordered>
                <Descriptions.Item label="结算时间">
                  {recordDetail.record.time_text}
                </Descriptions.Item>
                <Descriptions.Item label="目标">
                  {recordDetail.record.lap}周目 {recordDetail.record.boss}王
                </Descriptions.Item>
                <Descriptions.Item label="原始刀伤">
                  {formatNumber(recordDetail.record.damage)}
                </Descriptions.Item>
                <Descriptions.Item label="有效扣血">
                  {formatNumber(recordDetail.record.effective_damage)}
                </Descriptions.Item>
                <Descriptions.Item label="起始 / 实际时长">
                  {recordDetail.record.remain_time > 0
                    ? `${recordDetail.record.remain_time}s / ${recordDetail.record.battle_time}s`
                    : "未采集"}
                </Descriptions.Item>
                <Descriptions.Item label="原始标记">
                  {KIND_TEXT(recordDetail.record.raw_flag)}
                </Descriptions.Item>
                <Descriptions.Item label="当前结果">
                  {KIND_TEXT(recordDetail.record.flag)}
                </Descriptions.Item>
                <Descriptions.Item label="补偿来源">
                  {SOURCE_TEXT(recordDetail.record)}
                </Descriptions.Item>
              </Descriptions>

              {recordDetail.editable ? (
                <Card size="small" title="人工修正刀型">
                  <Space direction="vertical" size={12} style={{ width: "100%" }}>
                    <Row gutter={12}>
                      <Col xs={24} sm={10}>
                        <Text strong>修正刀型</Text>
                        <Select
                          style={{ width: "100%", marginTop: 6 }}
                          value={corrFlag}
                          onChange={(v) => {
                            setCorrFlag(v);
                            setCorrPreview(null);
                          }}
                          options={[
                            { value: "full", label: "完整刀" },
                            { value: "tail", label: "尾刀" },
                            { value: "comp", label: "补偿刀" },
                            { value: "auto", label: "撤销人工修正，恢复推断" },
                          ]}
                        />
                      </Col>
                      <Col xs={24} sm={14}>
                        <Text strong>补偿来源</Text>
                        <Select
                          style={{ width: "100%", marginTop: 6 }}
                          disabled={corrFlag !== "comp"}
                          value={corrSource}
                          onChange={(v) => {
                            setCorrSource(v);
                            setCorrPreview(null);
                          }}
                          options={[
                            { value: "", label: "按整日记录推断" },
                            ...(recordDetail.sources || []).map((s: any) => ({
                              value: String(s.id),
                              label: `#${s.id} · ${s.time_text} · ${s.lap}周目${s.boss}王`,
                            })),
                          ]}
                        />
                      </Col>
                    </Row>
                    <div>
                      <Text strong>修正原因</Text>
                      <Input.TextArea
                        style={{ marginTop: 6 }}
                        rows={2}
                        maxLength={200}
                        value={corrReason}
                        onChange={(e) => {
                          setCorrReason(e.target.value);
                          setCorrPreview(null);
                        }}
                        placeholder="请说明修正原因"
                      />
                    </div>
                    <Space>
                      <Button loading={corrPreviewing} onClick={handlePreviewCorrection}>
                        预览整日影响
                      </Button>
                      <Button
                        type="primary"
                        disabled={!corrPreview}
                        loading={corrSaving}
                        onClick={handleSaveCorrection}
                      >
                        确认保存
                      </Button>
                    </Space>

                    {corrPreview ? (
                      <Card
                        size="small"
                        title="整日影响预览"
                        style={{ background: "var(--dr-surface-soft)" }}
                      >
                        <Space direction="vertical" size={8} style={{ width: "100%" }}>
                          <Text>
                            折算：{corrPreview.before?.knife_label} →{" "}
                            <Text strong>{corrPreview.after?.knife_label}</Text>
                          </Text>
                          {corrPreview.after?.status !== "ok" ? (
                            <Alert
                              type="warning"
                              showIcon
                              message={
                                corrPreview.after?.issue || "采集不足，补偿库存仍待核验"
                              }
                            />
                          ) : null}
                          <Table
                            size="small"
                            pagination={false}
                            scroll={{ x: "max-content" }}
                            rowKey="id"
                            dataSource={corrPreview.after?.records || []}
                            columns={[
                              {
                                title: "记录",
                                render: (_, r: any) => `#${r.id} ${r.time_text}`,
                              },
                              {
                                title: "原结果",
                                render: (_, r: any) => {
                                  const before = (corrPreview.before?.records || []).find(
                                    (b: any) => b.id === r.id,
                                  );
                                  return KIND_TEXT(before?.flag);
                                },
                              },
                              {
                                title: "预览结果",
                                render: (_, r: any) => KIND_TEXT(r.flag),
                              },
                              {
                                title: "来源",
                                render: (_, r: any) => SOURCE_TEXT(r),
                              },
                            ]}
                          />
                        </Space>
                      </Card>
                    ) : null}
                  </Space>
                </Card>
              ) : null}

              <Card size="small" title="修正历史（最近 20 条）">
                {recordDetail.record.history?.length ? (
                  <Timeline
                    items={recordDetail.record.history.map((entry: any) => ({
                      children: (
                        <div>
                          <Text strong>
                            #{entry.revision} · {entry.actor} · {entry.reason}
                          </Text>
                          <div>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {formatDateTime(entry.time)}
                            </Text>
                          </div>
                        </div>
                      ),
                    }))}
                  />
                ) : (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无人工修正记录" />
                )}
              </Card>
            </Space>
          ) : null}
        </Spin>
      </Drawer>
    </Space>
  );
};
