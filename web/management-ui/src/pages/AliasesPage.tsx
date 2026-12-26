import React, { useCallback, useEffect, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Checkbox,
  Col,
  Collapse,
  Descriptions,
  Divider,
  Empty,
  Form,
  Input,
  List,
  Modal,
  Row,
  Select,
  Space,
  Spin,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  CheckOutlined,
  CloseOutlined,
  LinkOutlined,
  ReloadOutlined,
  SearchOutlined,
  TagsOutlined,
} from "@ant-design/icons";
import { apiRequest, type DataSourceMeta } from "../api/client";
import { onManagementEvent } from "../api/events";
import { SnapshotStatusTag } from "../components/SnapshotStatusTag";

const { Text, Paragraph } = Typography;

const OPS: Record<string, string> = {
  ADD_ALIAS: "新增别名",
  RETRACT_EVIDENCE: "撤回来源证据",
  REPLACE_ALIAS: "替换别名",
  BLOCK_ALIAS: "屏蔽别名",
  UNBLOCK_ALIAS: "恢复别名",
  RELINK_GAME_SONGS: "调整作品关系",
  MAP_SOURCE_RECORD: "来源记录映射",
};

const STATUSES: Record<string, { label: string; color: string }> = {
  pending: { label: "待审核", color: "warning" },
  approved: { label: "已通过", color: "success" },
  rejected: { label: "已拒绝", color: "error" },
  withdrawn: { label: "已撤回", color: "default" },
  superseded: { label: "已替代", color: "default" },
};

const REASONS: Record<string, string> = {
  possible_rename: "疑似改名",
  duplicate_identity: "身份重复",
  duplicate_source_record_key: "来源编号重复",
  variant_changed: "音乐或谱面版本变化",
  incomplete_identity: "身份信息不足",
  retired_identity: "历史身份重新出现",
  approved_mapping_changed: "已批准的映射变化",
  source_record_changed: "来源原文变化",
  title_artist: "标题或作者相近",
  chart_variants: "同游戏、同曲名和作者的谱面变体",
  variant_or_uncertain: "音乐版本或关系需要确认",
};

function requestLabel(r: any): string {
  if (r.payload?.text) return r.payload.text;
  if (r.operation === "MAP_SOURCE_RECORD") {
    const decisionMap: Record<string, string> = {
      bind: "绑定现有收录",
      new: "确认新曲",
      reject: "忽略来源记录",
    };
    return `${decisionMap[r.payload?.decision] || "来源映射"} · ${r.payload?.game_code || ""}`;
  }
  if (r.operation === "RELINK_GAME_SONGS") {
    return r.payload?.mode === "merge" ? "合并作品关系" : "拆分作品关系";
  }
  return (r.songs || []).map((s: any) => s.title).join(" / ") || OPS[r.operation] || r.operation;
}

const SongCard: React.FC<{ song: any; compact?: boolean }> = ({ song, compact }) => {
  const markers = Array.isArray(song.chart_variant)
    ? song.chart_variant.join(" · ")
    : song.chart_variant;
  return (
    <Card
      size="small"
      style={{
        background: "var(--dr-surface-tint)",
        borderColor: "var(--dr-surface-tint-border)",
      }}
      bodyStyle={compact ? { padding: 10 } : undefined}
    >
      <Space direction="vertical" size={4} style={{ width: "100%" }}>
        <Space wrap size={[4, 4]}>
          <Tag color="blue">{song.game_code || "未知游戏"}</Tag>
          <Tag>ID {song.public_id ?? song.id ?? song.game_song_id}</Tag>
          {song.active === false ? <Tag color="default">已下架</Tag> : null}
        </Space>
        <Text strong>{song.title || "未知乐曲"}</Text>
        <Text type="secondary" style={{ fontSize: 12 }}>
          {song.artist || "作者未提供"}
        </Text>
        {markers ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            谱面标记：{markers}
          </Text>
        ) : null}
        {song.marker_aliases?.length ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            搜索标记：{song.marker_aliases.join("、")}
          </Text>
        ) : null}
      </Space>
    </Card>
  );
};

interface ActionModalState {
  title: string;
  description: string;
  needsReason: boolean;
  needsStaleConfirm?: boolean;
  replaceInitial?: string;
  onConfirm: (opts: { reason: string; confirmedStale: boolean; newText: string }) => Promise<void>;
}

export const AliasesPage: React.FC = () => {
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState("submit");
  const [me, setMe] = useState<any>(null);
  const [games, setGames] = useState<string[]>([]);
  const [initLoading, setInitLoading] = useState(true);
  const [snapshotMeta, setSnapshotMeta] = useState<DataSourceMeta | null>(null);

  // Search & song detail
  const [searchGame, setSearchGame] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchSummary, setSearchSummary] = useState("");
  const [searchResults, setSearchResults] = useState<any[]>([]);
  const [selectedSong, setSelectedSong] = useState<any>(null);
  const [songLoading, setSongLoading] = useState(false);
  const [aliasForm] = Form.useForm();
  const [submittingAlias, setSubmittingAlias] = useState(false);

  // My requests & Review queue
  const [myStatus, setMyStatus] = useState("pending");
  const [myList, setMyList] = useState<any[]>([]);
  const [myCursor, setMyCursor] = useState(0);
  const [myHasMore, setMyHasMore] = useState(false);
  const [myLoading, setMyLoading] = useState(false);

  const [reviewStatus, setReviewStatus] = useState("pending");
  const [reviewList, setReviewList] = useState<any[]>([]);
  const [reviewCursor, setReviewCursor] = useState(0);
  const [reviewHasMore, setReviewHasMore] = useState(false);
  const [reviewLoading, setReviewLoading] = useState(false);

  const [detailModalReq, setDetailModalReq] = useState<any>(null);
  const [reviewDetail, setReviewDetail] = useState<any>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Candidates & Imports & Relink
  const [candidates, setCandidates] = useState<any[]>([]);
  const [candidateCursor, setCandidateCursor] = useState(0);
  const [candidateHasMore, setCandidateHasMore] = useState(false);
  const [candidateLoading, setCandidateLoading] = useState(false);
  const [markerInputs, setMarkerInputs] = useState<Record<string, string>>({});

  const [imports, setImports] = useState<any[]>([]);
  const [currentBatch, setCurrentBatch] = useState<any>(null);
  const [pendingRecords, setPendingRecords] = useState<any[]>([]);
  const [pendingCursor, setPendingCursor] = useState(0);
  const [pendingHasMore, setPendingHasMore] = useState(false);
  const [mappingObservations, setMappingObservations] = useState<any[]>([]);
  const [selectedObs, setSelectedObs] = useState<any>(null);
  const [mappingQuery, setMappingQuery] = useState("");
  const [mappingHits, setMappingHits] = useState<any[]>([]);
  const [mappingTarget, setMappingTarget] = useState<any>(null);

  const [relinkGame, setRelinkGame] = useState("");
  const [relinkQuery, setRelinkQuery] = useState("");
  const [relinkHits, setRelinkHits] = useState<any[]>([]);
  const [relinkSelection, setRelinkSelection] = useState<any[]>([]);
  const [relinkMode, setRelinkMode] = useState<"merge" | "split">("merge");
  const [relinkReason, setRelinkReason] = useState("");

  // Shared Action Modal
  const [actionModal, setActionModal] = useState<ActionModalState | null>(null);
  const [actionReason, setActionReason] = useState("");
  const [actionStaleConfirmed, setActionStaleConfirmed] = useState(false);
  const [actionNewText, setActionNewText] = useState("");
  const [actionBusy, setActionBusy] = useState(false);

  const aliasApi = useCallback(
    <T = any,>(
      path: string,
      body?: unknown,
      options?: { forceRefresh?: boolean; onMeta?: (meta: DataSourceMeta) => void },
    ) => apiRequest<T>(`aliases/${path}`, body, options),
    [],
  );

  const loadRequests = useCallback(
    async (kind: "my" | "review", more = false, forceRefresh = false, silent = false) => {
      const isMy = kind === "my";
      const statusVal = isMy ? myStatus : reviewStatus;
      const afterVal = more ? (isMy ? myCursor : reviewCursor) : 0;
      if (!silent) {
        if (isMy) setMyLoading(true);
        else setReviewLoading(true);
      }
      try {
        const data = await aliasApi<any>(
          `requests?${new URLSearchParams({
            mine: String(isMy),
            status: statusVal,
            after: String(afterVal),
          })}`,
          undefined,
          isMy ? undefined : { forceRefresh, onMeta: setSnapshotMeta },
        );
        if (isMy) {
          setMyList((prev) => (more ? [...prev, ...(data.items || [])] : data.items || []));
          setMyCursor(data.next_cursor || 0);
          setMyHasMore(Boolean(data.has_more));
        } else {
          setReviewList((prev) => (more ? [...prev, ...(data.items || [])] : data.items || []));
          setReviewCursor(data.next_cursor || 0);
          setReviewHasMore(Boolean(data.has_more));
        }
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) {
          if (isMy) setMyLoading(false);
          else setReviewLoading(false);
        }
      }
    },
    [aliasApi, myStatus, reviewStatus, myCursor, reviewCursor, message],
  );

  const loadCandidates = useCallback(
    async (more = false, forceRefresh = false, silent = false) => {
      if (!silent) setCandidateLoading(true);
      try {
        const data = await aliasApi<any>(
          `candidates?after=${more ? candidateCursor : 0}`,
          undefined,
          { forceRefresh, onMeta: setSnapshotMeta },
        );
        setCandidates((prev) => (more ? [...prev, ...(data.items || [])] : data.items || []));
        setCandidateCursor(data.next_cursor || 0);
        setCandidateHasMore(Boolean(data.has_more));
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setCandidateLoading(false);
      }
    },
    [aliasApi, candidateCursor, message],
  );

  const loadImports = useCallback(
    async (forceRefresh = false, silent = false) => {
      try {
        const rows = await aliasApi<any[]>("imports", undefined, {
          forceRefresh,
          onMeta: setSnapshotMeta,
        });
        setImports(Array.isArray(rows) ? rows : []);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      }
    },
    [aliasApi, message],
  );

  useEffect(
    () =>
      onManagementEvent("snapshot", (ev) => {
        if (!ev.modules.includes("aliases")) return;
        if (activeTab === "review") loadRequests("review", false, false, true);
        else if (activeTab === "match") {
          loadCandidates(false, false, true);
          loadImports(false, true);
        }
      }),
    [activeTab, loadRequests, loadCandidates, loadImports],
  );

  useEffect(() => {
    let alive = true;
    setInitLoading(true);
    Promise.all([aliasApi("me"), aliasApi<string[]>("games")])
      .then(([profileData, gameList]) => {
        if (!alive) return;
        setMe(profileData);
        setGames(Array.isArray(gameList) ? gameList : []);
      })
      .catch((err: any) => {
        if (alive) message.error(err.message);
      })
      .finally(() => {
        if (alive) setInitLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [aliasApi, message]);

  useEffect(() => {
    if (!me) return;
    loadRequests("my", false);
  }, [me, myStatus]);

  useEffect(() => {
    if (!me || activeTab !== "review") return;
    loadRequests("review", false);
  }, [me, activeTab, reviewStatus]);

  useEffect(() => {
    if (!me || activeTab !== "match") return;
    loadCandidates(false);
    loadImports();
  }, [me, activeTab]);

  const handleSearch = async () => {
    if (!searchQuery.trim()) return;
    setSearchLoading(true);
    try {
      const data = await aliasApi<any>(
        `search?${new URLSearchParams({ q: searchQuery.trim(), game: searchGame })}`,
      );
      setSearchResults(data.items || []);
      let summary = data.items?.length
        ? `找到 ${data.total} 个收录${data.total > 50 ? "（显示前 50 个，请缩小范围）" : ""}`
        : "未找到匹配的乐曲。";
      if (data.unavailable_games?.length) {
        summary += ` 暂不可用：${data.unavailable_games.join("、")}`;
      }
      setSearchSummary(summary);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSearchLoading(false);
    }
  };

  const handleSelectSong = async (id: number) => {
    setSongLoading(true);
    try {
      const data = await aliasApi<any>(`songs/${id}`);
      setSelectedSong(data);
      aliasForm.setFieldsValue({
        scope: data.song?.chart_variant?.length ? "game_song" : "work",
        origin: "selected",
      });
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSongLoading(false);
    }
  };

  const handleAliasSubmit = async (values: any) => {
    if (!selectedSong?.song) return;
    setSubmittingAlias(true);
    try {
      const song = selectedSong.song;
      const payload: Record<string, any> = {
        game_song_id: song.id,
        text: values.text.trim(),
        scope: values.scope,
        origin_game: values.origin === "selected" ? song.game_code : null,
      };
      if (values.evidence_url?.trim()) {
        payload.evidence_url = values.evidence_url.trim();
      }
      const res = await aliasApi<any>("requests", {
        payload,
        reason: values.reason.trim(),
        idempotency_key: crypto.randomUUID(),
      });
      message.success(`已提交请求 #${res.id}，审核通过后生效`);
      aliasForm.resetFields(["text", "reason", "evidence_url"]);
      loadRequests("my", false);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setSubmittingAlias(false);
    }
  };

  const openActionModal = (cfg: ActionModalState) => {
    setActionReason("");
    setActionStaleConfirmed(false);
    setActionNewText(cfg.replaceInitial || "");
    setActionModal(cfg);
  };

  const handleActionOk = async () => {
    if (!actionModal) return;
    if (actionModal.needsReason && !actionReason.trim()) {
      message.warning("请填写理由");
      return;
    }
    if (actionModal.needsStaleConfirm && !actionStaleConfirmed) {
      message.warning("请先勾选确认按当前版本审核");
      return;
    }
    if (actionModal.replaceInitial !== undefined && !actionNewText.trim()) {
      message.warning("请输入新别名");
      return;
    }
    setActionBusy(true);
    try {
      await actionModal.onConfirm({
        reason: actionReason.trim(),
        confirmedStale: actionStaleConfirmed,
        newText: actionNewText.trim(),
      });
      setActionModal(null);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setActionBusy(false);
    }
  };

  const openRequestDetail = async (id: number, target: "modal" | "review") => {
    setDetailLoading(true);
    try {
      const req = await aliasApi<any>(`requests/${id}`);
      if (target === "modal") setDetailModalReq(req);
      else setReviewDetail(req);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setDetailLoading(false);
    }
  };

  const loadPendingBatch = async (batch: any, more = false) => {
    setCurrentBatch(batch);
    if (!more) {
      setMappingObservations([]);
      setSelectedObs(null);
      setMappingTarget(null);
    }
    try {
      const data = await aliasApi<any>(
        `imports/${batch.id}?after=${more ? pendingCursor : 0}`,
      );
      setPendingRecords((prev) => (more ? [...prev, ...(data.items || [])] : data.items || []));
      setPendingCursor(data.next_cursor || 0);
      setPendingHasMore(Boolean(data.has_more));
    } catch (err: any) {
      message.error(err.message);
    }
  };

  const loadObservations = async (pending: any) => {
    if (!currentBatch) return;
    setSelectedObs(null);
    setMappingTarget(null);
    setMappingHits([]);
    try {
      const records = await aliasApi<any[]>(
        `imports/${currentBatch.id}/records?${new URLSearchParams({ key: pending.external_key })}`,
      );
      setMappingObservations(Array.isArray(records) ? records : []);
    } catch (err: any) {
      message.error(err.message);
    }
  };

  const renderRequestDetailContent = (r: any, inReview: boolean) => {
    if (!r) return <Empty description="选择左侧请求查看详情" />;
    const st = STATUSES[r.status] || { label: r.status, color: "default" };
    return (
      <Space direction="vertical" size={14} style={{ width: "100%" }}>
        <Space>
          <Tag color={st.color}>{st.label}</Tag>
          <Text strong>
            #{r.id} · {OPS[r.operation] || r.operation}
          </Text>
        </Space>

        {(r.songs || []).map((s: any, idx: number) => (
          <SongCard key={s.id || idx} song={s} compact />
        ))}

        <Descriptions size="small" column={1} bordered>
          <Descriptions.Item label="申请内容">{requestLabel(r)}</Descriptions.Item>
          <Descriptions.Item label="范围 / 来源">
            {[
              r.payload?.scope === "work"
                ? "同作品所有收录"
                : r.payload?.scope === "game_song"
                  ? "仅当前收录"
                  : "",
              r.payload?.origin_game || "通用来源",
            ]
              .filter(Boolean)
              .join(" · ")}
          </Descriptions.Item>
          <Descriptions.Item label="影响游戏">
            {(r.affected_games || []).join("、") || "—"}
          </Descriptions.Item>
          <Descriptions.Item label="提交说明">{r.reason || "未提供"}</Descriptions.Item>
          {r.decision_reason ? (
            <Descriptions.Item label="处理理由">{r.decision_reason}</Descriptions.Item>
          ) : null}
        </Descriptions>

        {r.same_alias_candidates?.length ? (
          <div>
            <Text strong>同名别名已命中的候选</Text>
            <Space direction="vertical" size={8} style={{ width: "100%", marginTop: 8 }}>
              {r.same_alias_candidates.map((s: any, i: number) => (
                <SongCard key={s.id || i} song={s} compact />
              ))}
            </Space>
          </div>
        ) : null}

        {r.stale ? (
          <Alert
            type="warning"
            showIcon
            message="目标已发生变化，请核对当前歌曲、来源与影响范围"
            description={
              <Collapse
                ghost
                size="small"
                items={[
                  {
                    key: "ver",
                    label: "查看提交时 / 当前版本",
                    children: (
                      <pre className="dr-pre">
                        {JSON.stringify(
                          { 提交时: r.target_versions, 当前: r.current_target_versions },
                          null,
                          2,
                        )}
                      </pre>
                    ),
                  },
                ]}
              />
            }
          />
        ) : null}

        <Space wrap>
          {r.can_review ? (
            <>
              <Button
                type="primary"
                icon={<CheckOutlined />}
                onClick={() =>
                  openActionModal({
                    title: "通过此申请",
                    description: `#${r.id} · ${requestLabel(r)}`,
                    needsReason: true,
                    needsStaleConfirm: Boolean(r.stale),
                    onConfirm: async ({ reason }) => {
                      const body: any = { version: r.version, approve: true, reason };
                      if (r.stale) body.confirmed_target_versions = r.current_target_versions;
                      await aliasApi(`requests/${r.id}/review`, body);
                      message.success("已通过申请");
                      if (inReview) setReviewDetail(null);
                      else setDetailModalReq(null);
                      loadRequests("review", false);
                      loadRequests("my", false);
                      if (selectedSong?.song?.id) handleSelectSong(selectedSong.song.id);
                    },
                  })
                }
              >
                通过
              </Button>
              <Button
                danger
                icon={<CloseOutlined />}
                onClick={() =>
                  openActionModal({
                    title: "拒绝此申请",
                    description: `#${r.id} · ${requestLabel(r)}`,
                    needsReason: true,
                    needsStaleConfirm: Boolean(r.stale),
                    onConfirm: async ({ reason }) => {
                      const body: any = { version: r.version, approve: false, reason };
                      if (r.stale) body.confirmed_target_versions = r.current_target_versions;
                      await aliasApi(`requests/${r.id}/review`, body);
                      message.success("已拒绝申请");
                      if (inReview) setReviewDetail(null);
                      else setDetailModalReq(null);
                      loadRequests("review", false);
                      loadRequests("my", false);
                    },
                  })
                }
              >
                拒绝
              </Button>
            </>
          ) : r.status === "pending" ? (
            <Text type="secondary" style={{ fontSize: 12 }}>
              你不能审核此请求：自己或共同提交的请求必须由另一位管理员处理。
            </Text>
          ) : null}

          {r.can_withdraw ? (
            <Button
              onClick={() =>
                openActionModal({
                  title: "撤回申请",
                  description: "撤回后此请求不再占用待审额度。",
                  needsReason: false,
                  onConfirm: async () => {
                    await aliasApi(`requests/${r.id}/withdraw`, { version: r.version });
                    message.success("已撤回申请");
                    setDetailModalReq(null);
                    loadRequests("my", false);
                  },
                })
              }
            >
              撤回申请
            </Button>
          ) : null}
        </Space>
      </Space>
    );
  };

  const gameOptions = [
    { value: "", label: "全部游戏" },
    ...games.map((g) => ({ value: g, label: g })),
  ];

  const evidenceAliases = (selectedSong?.evidence || []).filter((e: any) => e.kind === "alias");
  const canManage = Boolean(me?.can_manage ?? me?.admin);
  const canReview = Boolean(me?.can_review ?? me?.admin);

  return (
    <Spin spinning={initLoading}>
      <Card
        title={
          <Space wrap>
            <TagsOutlined />
            <span>曲库别名审批工作台</span>
            {me ? (
              <Tag color={canManage ? "blue" : canReview ? "cyan" : "default"}>
                {me.label}
                {canManage ? " · 曲库管理" : canReview ? " · 审核员" : " · 提交者"}
              </Tag>
            ) : null}
          </Space>
        }
        extra={<SnapshotStatusTag meta={snapshotMeta} />}
      >
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            {
              key: "submit",
              label: "检索与提交",
              children: (
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Row gutter={[16, 16]}>
                    <Col xs={24} lg={11}>
                      <Card size="small" title="搜索乐曲">
                        <Space direction="vertical" size={12} style={{ width: "100%" }}>
                          <Select
                            style={{ width: "100%" }}
                            value={searchGame}
                            onChange={setSearchGame}
                            options={gameOptions}
                          />
                          <Input.Search
                            placeholder="输入曲名、ID 或已有别名"
                            enterButton="搜索"
                            loading={searchLoading}
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            onSearch={handleSearch}
                          />
                          {searchSummary ? (
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {searchSummary}
                            </Text>
                          ) : null}
                          <List
                            size="small"
                            dataSource={searchResults}
                            style={{ maxHeight: 460, overflowY: "auto" }}
                            locale={{ emptyText: "输入关键词搜索乐曲" }}
                            renderItem={(song) => (
                              <List.Item
                                style={{
                                  cursor: "pointer",
                                  padding: "10px 12px",
                                  borderRadius: 8,
                                  background:
                                    selectedSong?.song?.id === song.id
                                      ? "var(--dr-selected-bg)"
                                      : undefined,
                                }}
                                onClick={() => handleSelectSong(song.id)}
                              >
                                <Space direction="vertical" size={2} style={{ width: "100%" }}>
                                  <Space wrap>
                                    <Tag color="blue">{song.game_code}</Tag>
                                    <Text strong>{song.title}</Text>
                                  </Space>
                                  <Text type="secondary" style={{ fontSize: 12 }}>
                                    {[
                                      song.artist || "作者未提供",
                                      `ID ${song.public_id}`,
                                      song.matched_text && song.matched_text !== song.title
                                        ? `命中 ${song.matched_text}`
                                        : "",
                                    ]
                                      .filter(Boolean)
                                      .join(" · ")}
                                  </Text>
                                </Space>
                              </List.Item>
                            )}
                          />
                        </Space>
                      </Card>
                    </Col>

                    <Col xs={24} lg={13}>
                      <Card size="small" title="乐曲详情与别名操作">
                        <Spin spinning={songLoading}>
                          {!selectedSong?.song ? (
                            <Empty description="请在左侧搜索并选择一首乐曲" />
                          ) : (
                            <Space direction="vertical" size={14} style={{ width: "100%" }}>
                              <SongCard song={selectedSong.song} />
                              {selectedSong.music_variant ? (
                                <Text type="secondary">
                                  音乐版本：{selectedSong.music_variant}
                                </Text>
                              ) : null}

                              {selectedSong.entries?.length > 1 ? (
                                <Collapse
                                  size="small"
                                  items={[
                                    {
                                      key: "entries",
                                      label: `同作品关联收录（${selectedSong.entries.length} 个）`,
                                      children: (
                                        <Space
                                          direction="vertical"
                                          size={8}
                                          style={{ width: "100%" }}
                                        >
                                          {selectedSong.entries.map((entry: any) => (
                                            <SongCard key={entry.id} song={entry} compact />
                                          ))}
                                        </Space>
                                      ),
                                    },
                                  ]}
                                />
                              ) : null}

                              <div>
                                <Text strong>已有别名与来源（{evidenceAliases.length}）</Text>
                                <List
                                  size="small"
                                  style={{ marginTop: 8 }}
                                  dataSource={evidenceAliases}
                                  locale={{ emptyText: "暂无别名" }}
                                  renderItem={(ev: any) => (
                                    <List.Item
                                      actions={
                                        canManage
                                          ? [
                                              <Button
                                                key="retract"
                                                size="small"
                                                onClick={() =>
                                                  openActionModal({
                                                    title: "撤回来源证据",
                                                    description: `别名：${ev.text}`,
                                                    needsReason: true,
                                                    onConfirm: async ({ reason }) => {
                                                      const res = await aliasApi("requests", {
                                                        operation: "RETRACT_EVIDENCE",
                                                        payload: { evidence_id: ev.id },
                                                        reason,
                                                        idempotency_key: crypto.randomUUID(),
                                                      });
                                                      message.success(
                                                        `已提交请求 #${res.id}，由另一位管理员审核后生效`,
                                                      );
                                                      loadRequests("my", false);
                                                    },
                                                  })
                                                }
                                              >
                                                撤回
                                              </Button>,
                                              <Button
                                                key="replace"
                                                size="small"
                                                onClick={() =>
                                                  openActionModal({
                                                    title: "替换别名",
                                                    description: "替换原证据并生成新别名证据；通过审核后生效。",
                                                    needsReason: true,
                                                    replaceInitial: ev.source_text ?? ev.text,
                                                    onConfirm: async ({ reason, newText }) => {
                                                      const res = await aliasApi("requests", {
                                                        operation: "REPLACE_ALIAS",
                                                        payload: {
                                                          evidence_id: ev.id,
                                                          game_song_id: ev.anchor_id,
                                                          text: newText,
                                                          scope: ev.scope,
                                                          origin_game: ev.origin_game,
                                                        },
                                                        reason,
                                                        idempotency_key: crypto.randomUUID(),
                                                      });
                                                      message.success(`已提交替换请求 #${res.id}`);
                                                      loadRequests("my", false);
                                                    },
                                                  })
                                                }
                                              >
                                                替换
                                              </Button>,
                                              <Button
                                                key="block"
                                                size="small"
                                                danger={ev.effective}
                                                onClick={() =>
                                                  openActionModal({
                                                    title: ev.effective ? "屏蔽别名" : "恢复别名",
                                                    description: `作用于整个作品（${ev.text}）；通过审核后生效。`,
                                                    needsReason: true,
                                                    onConfirm: async ({ reason }) => {
                                                      const res = await aliasApi("requests", {
                                                        operation: ev.effective
                                                          ? "BLOCK_ALIAS"
                                                          : "UNBLOCK_ALIAS",
                                                        payload: {
                                                          game_song_id: selectedSong.song.id,
                                                          text: ev.text,
                                                        },
                                                        reason,
                                                        idempotency_key: crypto.randomUUID(),
                                                      });
                                                      message.success(`已提交请求 #${res.id}`);
                                                      loadRequests("my", false);
                                                    },
                                                  })
                                                }
                                              >
                                                {ev.effective ? "屏蔽" : "恢复"}
                                              </Button>,
                                            ]
                                          : undefined
                                      }
                                    >
                                      <List.Item.Meta
                                        title={ev.text}
                                        description={`${ev.source_key} · ${ev.origin_game || "通用来源"} · ${ev.scope === "work" ? "作品共享" : "单一收录"}${ev.effective ? "" : " · 当前未生效"}`}
                                      />
                                    </List.Item>
                                  )}
                                />
                              </div>

                              <Divider style={{ margin: "8px 0" }} />

                              <Form
                                form={aliasForm}
                                layout="vertical"
                                onFinish={handleAliasSubmit}
                                initialValues={{ scope: "work", origin: "selected" }}
                              >
                                <Row gutter={12}>
                                  <Col xs={24} sm={12}>
                                    <Form.Item
                                      label="新别名"
                                      name="text"
                                      rules={[{ required: true, message: "请输入别名" }]}
                                    >
                                      <Input maxLength={256} placeholder="例如 公交车" />
                                    </Form.Item>
                                  </Col>
                                  <Col xs={24} sm={12}>
                                    <Form.Item label="适用范围" name="scope">
                                      <Select
                                        options={[
                                          { value: "work", label: "同一作品的所有游戏收录" },
                                          { value: "game_song", label: "仅当前游戏的这一收录" },
                                        ]}
                                      />
                                    </Form.Item>
                                  </Col>
                                  <Col xs={24} sm={12}>
                                    <Form.Item label="别名来源" name="origin">
                                      <Select
                                        options={[
                                          {
                                            value: "selected",
                                            label: `来自 ${selectedSong.song.game_code}`,
                                          },
                                          { value: "general", label: "通用来源，不优先推断游戏" },
                                        ]}
                                      />
                                    </Form.Item>
                                  </Col>
                                  <Col xs={24} sm={12}>
                                    <Form.Item label="参考链接（选填）" name="evidence_url">
                                      <Input placeholder="https://..." />
                                    </Form.Item>
                                  </Col>
                                </Row>
                                <Form.Item
                                  label="提交说明"
                                  name="reason"
                                  rules={[{ required: true, message: "请填写提交说明" }]}
                                >
                                  <Input.TextArea rows={2} maxLength={500} placeholder="说明来源或使用场景" />
                                </Form.Item>
                                <Button type="primary" htmlType="submit" loading={submittingAlias}>
                                  提交别名申请
                                </Button>
                              </Form>
                            </Space>
                          )}
                        </Spin>
                      </Card>
                    </Col>
                  </Row>

                  <Card
                    size="small"
                    title="我的提交"
                    extra={
                      <Space>
                        <Select
                          style={{ width: 130 }}
                          value={myStatus}
                          onChange={setMyStatus}
                          options={[
                            { value: "pending", label: "待审核" },
                            { value: "", label: "全部状态" },
                            { value: "approved", label: "已通过" },
                            { value: "rejected", label: "已拒绝" },
                            { value: "withdrawn", label: "已撤回" },
                          ]}
                        />
                        <Button
                          icon={<ReloadOutlined />}
                          loading={myLoading}
                          onClick={() => loadRequests("my", false)}
                        >
                          刷新
                        </Button>
                      </Space>
                    }
                  >
                    <List
                      loading={myLoading}
                      dataSource={myList}
                      locale={{ emptyText: "目前没有此状态的请求" }}
                      renderItem={(r) => {
                        const st = STATUSES[r.status] || { label: r.status, color: "default" };
                        return (
                          <List.Item
                            actions={[
                              <Button
                                key="detail"
                                size="small"
                                onClick={() => openRequestDetail(r.id, "modal")}
                              >
                                查看详情
                              </Button>,
                            ]}
                          >
                            <List.Item.Meta
                              title={
                                <Space wrap>
                                  <Tag color={st.color}>{st.label}</Tag>
                                  <Text strong>
                                    #{r.id} · {OPS[r.operation] || r.operation} · {requestLabel(r)}
                                  </Text>
                                </Space>
                              }
                              description={
                                (r.songs || [])
                                  .map((s: any) => `${s.game_code} · ${s.title}`)
                                  .join(" / ") || (r.affected_games || []).join("、")
                              }
                            />
                          </List.Item>
                        );
                      }}
                    />
                    {myHasMore ? (
                      <div style={{ textAlign: "center", marginTop: 12 }}>
                        <Button onClick={() => loadRequests("my", true)}>加载更多</Button>
                      </div>
                    ) : null}
                  </Card>
                </Space>
              ),
            },
            ...(canReview
              ? [
                  {
                    key: "review",
                    label: "审核队列",
                    children: (
                      <Row gutter={[16, 16]}>
                        <Col xs={24} lg={11}>
                          <Card
                            size="small"
                            title="待处理队列"
                            extra={
                              <Space>
                                <Select
                                  style={{ width: 120 }}
                                  value={reviewStatus}
                                  onChange={setReviewStatus}
                                  options={[
                                    { value: "pending", label: "待审核" },
                                    { value: "", label: "全部状态" },
                                    { value: "approved", label: "已通过" },
                                    { value: "rejected", label: "已拒绝" },
                                  ]}
                                />
                                <Button
                                  icon={<ReloadOutlined />}
                                  loading={reviewLoading}
                                  onClick={() => loadRequests("review", false, true)}
                                />
                              </Space>
                            }
                          >
                            <List
                              loading={reviewLoading && !reviewList.length}
                              dataSource={reviewList}
                              locale={{ emptyText: "队列为空" }}
                              renderItem={(r) => {
                                const st = STATUSES[r.status] || {
                                  label: r.status,
                                  color: "default",
                                };
                                return (
                                  <List.Item
                                    style={{
                                      cursor: "pointer",
                                      padding: "10px 12px",
                                      borderRadius: 8,
                                      background:
                                        reviewDetail?.id === r.id
                                          ? "var(--dr-selected-bg)"
                                          : undefined,
                                    }}
                                    onClick={() => openRequestDetail(r.id, "review")}
                                  >
                                    <List.Item.Meta
                                      title={
                                        <Space wrap>
                                          <Tag color={st.color}>{st.label}</Tag>
                                          <Text strong>
                                            #{r.id} · {OPS[r.operation] || r.operation}
                                          </Text>
                                        </Space>
                                      }
                                      description={requestLabel(r)}
                                    />
                                  </List.Item>
                                );
                              }}
                            />
                            {reviewHasMore ? (
                              <div style={{ textAlign: "center", marginTop: 12 }}>
                                <Button onClick={() => loadRequests("review", true)}>
                                  加载更多
                                </Button>
                              </div>
                            ) : null}
                          </Card>
                        </Col>
                        <Col xs={24} lg={13}>
                          <Card size="small" title="核对影响">
                            <Spin spinning={detailLoading}>
                              {renderRequestDetailContent(reviewDetail, true)}
                            </Spin>
                          </Card>
                        </Col>
                      </Row>
                    ),
                  },
                ]
              : []),
            ...(canManage
              ? [
                  {
                    key: "match",
                    label: "作品关系与来源映射",
                    children: (
                      <Space direction="vertical" size={16} style={{ width: "100%" }}>
                        <Card
                          size="small"
                          title="待确认音乐关联候选"
                          extra={
                            <Space>
                              <Button
                                onClick={() =>
                                  openActionModal({
                                    title: "重新计算曲库匹配",
                                    description:
                                      "将自动关联规则明确确认的同一音乐，并重新生成需要人工确认的候选。",
                                    needsReason: false,
                                    onConfirm: async () => {
                                      await aliasApi("associate", {});
                                      message.success("已触发曲库匹配重算");
                                      loadCandidates(false);
                                    },
                                  })
                                }
                              >
                                重新计算匹配
                              </Button>
                              <Button
                                icon={<ReloadOutlined />}
                                loading={candidateLoading}
                                onClick={() => loadCandidates(false, true)}
                              />
                            </Space>
                          }
                        >
                          <Spin delay={180} spinning={candidateLoading && !candidates.length}>
                            {!candidates.length ? (
                              <Empty description="暂无待确认的音乐关联候选" />
                            ) : (
                              <Row gutter={[12, 12]}>
                                {candidates.map((row) => (
                                  <Col xs={24} xl={12} key={row.id}>
                                    <Card
                                      size="small"
                                      title={`候选 #${row.id} · ${(row.songs || []).length} 个收录`}
                                      extra={
                                        <Tag>{REASONS[row.reason] || row.reason}</Tag>
                                      }
                                    >
                                      <Space
                                        direction="vertical"
                                        size={10}
                                        style={{ width: "100%" }}
                                      >
                                        <Row gutter={[8, 8]}>
                                          {(row.songs || []).map((song: any) => (
                                            <Col xs={24} sm={12} key={song.id}>
                                              <SongCard song={song} compact />
                                              {song.chart_variant?.length ? (
                                                <Input
                                                  size="small"
                                                  style={{ marginTop: 6 }}
                                                  disabled={row.stale}
                                                  placeholder="新增搜索标记（逗号分隔）"
                                                  value={markerInputs[`${row.id}:${song.id}`] || ""}
                                                  onChange={(e) =>
                                                    setMarkerInputs((m) => ({
                                                      ...m,
                                                      [`${row.id}:${song.id}`]: e.target.value,
                                                    }))
                                                  }
                                                />
                                              ) : null}
                                            </Col>
                                          ))}
                                        </Row>
                                        {row.stale ? (
                                          <Alert
                                            type="warning"
                                            showIcon
                                            message="歌曲版本已变化，请重新计算匹配"
                                          />
                                        ) : null}
                                        <Space>
                                          <Button
                                            type="primary"
                                            disabled={row.stale}
                                            onClick={() => {
                                              const markers: Record<number, string[]> = {};
                                              for (const song of row.songs || []) {
                                                const raw =
                                                  markerInputs[`${row.id}:${song.id}`] || "";
                                                const labels = raw
                                                  .split(/[，,、\n]+/)
                                                  .map((s) => s.trim())
                                                  .filter(Boolean);
                                                if (labels.length) markers[song.id] = labels;
                                              }
                                              openActionModal({
                                                title: "确认同一音乐",
                                                description: "确认后将关联组内全部作品。",
                                                needsReason: true,
                                                onConfirm: async ({ reason }) => {
                                                  await aliasApi(`candidates/${row.id}/decide`, {
                                                    version: row.version,
                                                    approve: true,
                                                    reason,
                                                    marker_aliases: markers,
                                                  });
                                                  message.success("已确认关联");
                                                  loadCandidates(false);
                                                },
                                              });
                                            }}
                                          >
                                            确认同一音乐
                                          </Button>
                                          <Button
                                            disabled={row.stale}
                                            onClick={() =>
                                              openActionModal({
                                                title: "拒绝关联",
                                                description: "标记这些收录不是同一音乐。",
                                                needsReason: true,
                                                onConfirm: async ({ reason }) => {
                                                  await aliasApi(`candidates/${row.id}/decide`, {
                                                    version: row.version,
                                                    approve: false,
                                                    reason,
                                                  });
                                                  message.success("已拒绝关联");
                                                  loadCandidates(false);
                                                },
                                              })
                                            }
                                          >
                                            不是同一音乐
                                          </Button>
                                        </Space>
                                      </Space>
                                    </Card>
                                  </Col>
                                ))}
                              </Row>
                            )}
                            {candidateHasMore ? (
                              <div style={{ textAlign: "center", marginTop: 12 }}>
                                <Button onClick={() => loadCandidates(true)}>加载更多</Button>
                              </div>
                            ) : null}
                          </Spin>
                        </Card>

                        <Card
                          size="small"
                          title="来源数据集待定记录映射"
                          extra={
                            <Button icon={<ReloadOutlined />} onClick={() => loadImports(true)}>
                              刷新数据集
                            </Button>
                          }
                        >
                          <Space wrap style={{ marginBottom: 12 }}>
                            {imports.length ? (
                              imports.map((b) => (
                                <Button
                                  key={b.id}
                                  type={currentBatch?.id === b.id ? "primary" : "default"}
                                  onClick={() => loadPendingBatch(b, false)}
                                >
                                  {b.game_code}（可用 {b.available} / 待定 {b.pending} · v
                                  {b.sync_version}）
                                </Button>
                              ))
                            ) : (
                              <Text type="secondary">当前没有导入记录</Text>
                            )}
                          </Space>

                          {currentBatch ? (
                            <Row gutter={[16, 16]}>
                              <Col xs={24} lg={10}>
                                <List
                                  size="small"
                                  dataSource={pendingRecords}
                                  locale={{ emptyText: "此数据集没有待定记录" }}
                                  renderItem={(r) => (
                                    <List.Item
                                      style={{ cursor: "pointer" }}
                                      onClick={() => loadObservations(r)}
                                    >
                                      <List.Item.Meta
                                        title={r.title || "无标题记录"}
                                        description={`${REASONS[r.reason] || r.reason} · ${r.record_count || 1} 条来源观察`}
                                      />
                                    </List.Item>
                                  )}
                                />
                                {pendingHasMore ? (
                                  <Button
                                    style={{ marginTop: 8 }}
                                    onClick={() => loadPendingBatch(currentBatch, true)}
                                  >
                                    加载更多
                                  </Button>
                                ) : null}
                              </Col>
                              <Col xs={24} lg={14}>
                                {mappingObservations.length ? (
                                  <Space direction="vertical" size={12} style={{ width: "100%" }}>
                                    {mappingObservations.map((obs, idx) => (
                                      <Card size="small" key={idx}>
                                        <SongCard
                                          song={{
                                            ...obs,
                                            game_code: currentBatch.game_code,
                                            public_id: obs.source_record_key || "来源未提供",
                                          }}
                                          compact
                                        />
                                        <Space style={{ marginTop: 8 }}>
                                          <Button
                                            size="small"
                                            type="primary"
                                            onClick={() => {
                                              setSelectedObs(obs);
                                              setMappingQuery(obs.title || "");
                                              setMappingTarget(null);
                                              setMappingHits([]);
                                            }}
                                          >
                                            处理这条记录
                                          </Button>
                                        </Space>
                                      </Card>
                                    ))}
                                    {selectedObs ? (
                                      <Card size="small" title="提交来源映射">
                                        <Space
                                          direction="vertical"
                                          size={10}
                                          style={{ width: "100%" }}
                                        >
                                          <Input.Search
                                            value={mappingQuery}
                                            onChange={(e) => setMappingQuery(e.target.value)}
                                            enterButton="搜索同游戏曲目"
                                            onSearch={async () => {
                                              const res = await aliasApi<any>(
                                                `search?${new URLSearchParams({
                                                  q: mappingQuery.trim(),
                                                  game: currentBatch.game_code,
                                                })}`,
                                              );
                                              setMappingHits(res.items || []);
                                            }}
                                          />
                                          {mappingHits.length ? (
                                            <List
                                              size="small"
                                              style={{ maxHeight: 200, overflowY: "auto" }}
                                              dataSource={mappingHits}
                                              renderItem={(s) => (
                                                <List.Item
                                                  style={{
                                                    cursor: "pointer",
                                                    background:
                                                      mappingTarget?.id === s.id
                                                        ? "var(--dr-selected-bg)"
                                                        : undefined,
                                                  }}
                                                  onClick={() => setMappingTarget(s)}
                                                >
                                                  {s.game_code} · {s.title} (ID {s.public_id})
                                                </List.Item>
                                              )}
                                            />
                                          ) : null}
                                          <Space wrap>
                                            {(
                                              [
                                                ["bind", "绑定所选收录"],
                                                ["new", "确认这是新曲"],
                                                ["reject", "忽略错误记录"],
                                              ] as const
                                            ).map(([decision, text]) => (
                                              <Button
                                                key={decision}
                                                type={decision === "bind" ? "primary" : "default"}
                                                onClick={() => {
                                                  if (decision === "bind" && !mappingTarget) {
                                                    message.warning("请先搜索并选择目标收录");
                                                    return;
                                                  }
                                                  openActionModal({
                                                    title: text,
                                                    description: `来源：${selectedObs.title} · ${currentBatch.game_code}`,
                                                    needsReason: true,
                                                    onConfirm: async ({ reason }) => {
                                                      const res = await aliasApi("requests", {
                                                        operation: "MAP_SOURCE_RECORD",
                                                        payload: {
                                                          game_code: currentBatch.game_code,
                                                          provider: currentBatch.provider,
                                                          namespace: currentBatch.namespace,
                                                          external_key: selectedObs.external_key,
                                                          record_selector:
                                                            selectedObs.record_selector,
                                                          decision,
                                                          ...(decision === "bind"
                                                            ? { target_id: mappingTarget.id }
                                                            : {}),
                                                        },
                                                        reason,
                                                        idempotency_key: crypto.randomUUID(),
                                                      });
                                                      message.success(`已提交请求 #${res.id}`);
                                                      loadRequests("my", false);
                                                    },
                                                  });
                                                }}
                                              >
                                                {text}
                                              </Button>
                                            ))}
                                          </Space>
                                        </Space>
                                      </Card>
                                    ) : null}
                                  </Space>
                                ) : (
                                  <Empty description="点击左侧待定记录查看来源观察" />
                                )}
                              </Col>
                            </Row>
                          ) : null}
                        </Card>

                        <Card
                          size="small"
                          title={
                            <Space>
                              <LinkOutlined />
                              <span>手动调整作品关系（合并 / 拆分）</span>
                            </Space>
                          }
                        >
                          <Space direction="vertical" size={12} style={{ width: "100%" }}>
                            <Space wrap>
                              <Select
                                style={{ width: 160 }}
                                value={relinkGame}
                                onChange={setRelinkGame}
                                options={gameOptions}
                              />
                              <Input.Search
                                style={{ width: 280, maxWidth: "100%" }}
                                placeholder="搜索要调整关系的收录"
                                value={relinkQuery}
                                onChange={(e) => setRelinkQuery(e.target.value)}
                                enterButton={<SearchOutlined />}
                                onSearch={async () => {
                                  if (!relinkQuery.trim()) return;
                                  const res = await aliasApi<any>(
                                    `search?${new URLSearchParams({
                                      q: relinkQuery.trim(),
                                      game: relinkGame,
                                    })}`,
                                  );
                                  setRelinkHits(res.items || []);
                                }}
                              />
                            </Space>
                            {relinkHits.length ? (
                              <List
                                size="small"
                                style={{ maxHeight: 200, overflowY: "auto" }}
                                dataSource={relinkHits}
                                renderItem={(s) => (
                                  <List.Item
                                    actions={[
                                      <Button
                                        key="add"
                                        size="small"
                                        onClick={() => {
                                          if (!relinkSelection.some((x) => x.id === s.id)) {
                                            setRelinkSelection((prev) => [...prev, s]);
                                          }
                                        }}
                                      >
                                        加入已选
                                      </Button>,
                                    ]}
                                  >
                                    {s.game_code} · {s.title} (ID {s.public_id})
                                  </List.Item>
                                )}
                              />
                            ) : null}
                            <Space wrap>
                              {relinkSelection.map((s) => (
                                <Tag
                                  key={s.id}
                                  color="blue"
                                  closable
                                  onClose={() =>
                                    setRelinkSelection((prev) => prev.filter((x) => x.id !== s.id))
                                  }
                                >
                                  {s.game_code} · {s.title}
                                </Tag>
                              ))}
                            </Space>
                            <Row gutter={12}>
                              <Col xs={24} sm={8}>
                                <Select
                                  style={{ width: "100%" }}
                                  value={relinkMode}
                                  onChange={setRelinkMode}
                                  options={[
                                    { value: "merge", label: "合并到同一作品" },
                                    { value: "split", label: "将所选收录拆为独立作品" },
                                  ]}
                                />
                              </Col>
                              <Col xs={24} sm={12}>
                                <Input
                                  placeholder="填写调整理由"
                                  value={relinkReason}
                                  onChange={(e) => setRelinkReason(e.target.value)}
                                />
                              </Col>
                              <Col xs={24} sm={4}>
                                <Button
                                  type="primary"
                                  block
                                  onClick={async () => {
                                    if (relinkSelection.length < (relinkMode === "merge" ? 2 : 1)) {
                                      message.warning(
                                        relinkMode === "merge"
                                          ? "合并至少选择两个收录"
                                          : "请至少选择一个收录",
                                      );
                                      return;
                                    }
                                    if (!relinkReason.trim()) {
                                      message.warning("请填写调整理由");
                                      return;
                                    }
                                    try {
                                      const res = await aliasApi<any>("requests", {
                                        operation: "RELINK_GAME_SONGS",
                                        payload: {
                                          song_ids: relinkSelection.map((s) => s.id),
                                          mode: relinkMode,
                                        },
                                        reason: relinkReason.trim(),
                                        idempotency_key: crypto.randomUUID(),
                                      });
                                      message.success(`已提交请求 #${res.id}`);
                                      setRelinkSelection([]);
                                      setRelinkReason("");
                                      loadRequests("my", false);
                                    } catch (err: any) {
                                      message.error(err.message);
                                    }
                                  }}
                                >
                                  提交
                                </Button>
                              </Col>
                            </Row>
                          </Space>
                        </Card>
                      </Space>
                    ),
                  },
                ]
              : []),
          ]}
        />
      </Card>

      <Modal
        title="请求详情"
        open={Boolean(detailModalReq)}
        onCancel={() => setDetailModalReq(null)}
        footer={null}
        width={680}
      >
        <Spin spinning={detailLoading}>
          {renderRequestDetailContent(detailModalReq, false)}
        </Spin>
      </Modal>

      <Modal
        title={actionModal?.title}
        open={Boolean(actionModal)}
        onCancel={() => setActionModal(null)}
        onOk={handleActionOk}
        confirmLoading={actionBusy}
      >
        <Space direction="vertical" size={12} style={{ width: "100%" }}>
          {actionModal?.description ? <Paragraph>{actionModal.description}</Paragraph> : null}
          {actionModal?.replaceInitial !== undefined ? (
            <div>
              <Text strong>新别名</Text>
              <Input
                style={{ marginTop: 4 }}
                maxLength={256}
                value={actionNewText}
                onChange={(e) => setActionNewText(e.target.value)}
              />
            </div>
          ) : null}
          {actionModal?.needsStaleConfirm ? (
            <Checkbox
              checked={actionStaleConfirmed}
              onChange={(e) => setActionStaleConfirmed(e.target.checked)}
            >
              我已核对目标变化，确认按当前版本审核。
            </Checkbox>
          ) : null}
          {actionModal?.needsReason ? (
            <div>
              <Text strong>理由</Text>
              <Input.TextArea
                style={{ marginTop: 4 }}
                rows={3}
                value={actionReason}
                onChange={(e) => setActionReason(e.target.value)}
                placeholder="请填写操作或审核理由"
              />
            </div>
          ) : null}
        </Space>
      </Modal>
    </Spin>
  );
};
