import React, { useCallback, useEffect, useState } from "react";
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Empty,
  Form,
  Input,
  Popconfirm,
  Row,
  Segmented,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  ClearOutlined,
  ControlOutlined,
  CopyOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SwapOutlined,
  ThunderboltOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import {
  apiRequest,
  copyText,
  type DataSourceMeta,
  formatDateTime,
  shortUuid,
} from "../api/client";
import { useDirectory } from "../api/directory";
import { onManagementEvent } from "../api/events";
import { SnapshotStatusTag } from "../components/SnapshotStatusTag";
import type { Profile } from "../types";

const { Text, Paragraph } = Typography;

const PROBE_KIND_META: Record<string, { label: string; color: string }> = {
  loop_lag: { label: "事件循环卡顿", color: "orange" },
  loop_stall: { label: "主线程抓栈", color: "red" },
  threadpool_lag: { label: "线程池拥塞", color: "volcano" },
  snapshot_slow: { label: "慢快照", color: "gold" },
  rpc_slow: { label: "慢 RPC", color: "purple" },
};

function formatUptime(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "—";
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days}天 ${hours}小时 ${mins}分`;
  if (hours > 0) return `${hours}小时 ${mins}分`;
  if (mins > 0) return `${mins}分 ${secs}秒`;
  return `${secs}秒`;
}

function formatProbeDuration(ev: any): string {
  if (!ev || typeof ev !== "object") return "—";
  if (ev.kind === "loop_lag" && ev.lag_ms != null) return `${ev.lag_ms} ms`;
  if (ev.kind === "loop_stall" && ev.blocked_ms != null) return `${ev.blocked_ms} ms`;
  if (ev.kind === "threadpool_lag" && ev.queue_ms != null) return `${ev.queue_ms} ms`;
  if (ev.kind === "snapshot_slow") {
    return `构建 ${ev.build_ms ?? 0}ms / 推送 ${ev.push_ms ?? 0}ms`;
  }
  if (ev.kind === "rpc_slow" && ev.duration_ms != null) return `${ev.duration_ms} ms`;
  return "—";
}

function formatProbeDetail(ev: any): string {
  if (!ev || typeof ev !== "object") return "—";
  if (ev.kind === "loop_lag") {
    return `协程数=${ev.tasks_total ?? "?"} | Top=${ev.top_tasks || "none"}`;
  }
  if (ev.kind === "loop_stall") {
    return ev.stack || "unavailable";
  }
  if (ev.kind === "threadpool_lag") {
    return ev.workers || "none";
  }
  if (ev.kind === "snapshot_slow") {
    return `module=${ev.module || "-"} scope=${ev.scope || "all"} items=${ev.items ?? 0}`;
  }
  if (ev.kind === "rpc_slow") {
    const target = ev.module ? `${ev.module}/${ev.path || ""}` : ev.action || "-";
    return `${ev.action || "-"} (${target}) status=${ev.status ?? "-"}`;
  }
  return JSON.stringify(ev);
}

interface OpsPageProps {
  profile: Profile;
}

export const OpsPage: React.FC<OpsPageProps> = ({ profile }) => {
  const { message } = AntdApp.useApp();
  const directory = useDirectory();
  const [activeTab, setActiveTab] = useState("openid");
  const [busyKey, setBusyKey] = useState("");
  const [snapshotMeta, setSnapshotMeta] = useState<Record<string, DataSourceMeta | null>>({});

  // ── 1. OpenID ops ─────────────────────────────────────────────
  const [openIdOps, setOpenIdOps] = useState<any>(null);
  const [openIdLoading, setOpenIdLoading] = useState(false);
  const [approveForm] = Form.useForm();
  const [issueForm] = Form.useForm();
  const [issuedRecovery, setIssuedRecovery] = useState<{
    confirm_code: string;
    command: string;
  } | null>(null);

  // ── 2. Maintenance ops ────────────────────────────────────────
  const [maintData, setMaintData] = useState<any>(null);
  const [maintLoading, setMaintLoading] = useState(false);

  // ── 3. Priconne ops ───────────────────────────────────────────
  const [pcrStatus, setPcrStatus] = useState<any>(null);
  const [pcrLoading, setPcrLoading] = useState(false);
  const [unrestoredPreview, setUnrestoredPreview] = useState<any>(null);
  const [cleanupRoom, setCleanupRoom] = useState("");
  const [cleanupPreview, setCleanupPreview] = useState<any>(null);
  const [devicePreview, setDevicePreview] = useState<any>(null);

  // ── 4. Arena ops ──────────────────────────────────────────────
  const [arenaStatus, setArenaStatus] = useState<any>(null);
  const [arenaLoading, setArenaLoading] = useState(false);
  const [windowInput, setWindowInput] = useState("");
  const [bulkPreview, setBulkPreview] = useState<any>(null);
  const [removeTarget, setRemoveTarget] = useState("");
  const [removePreview, setRemovePreview] = useState<any>(null);

  // ── 5. Runtime probe & uplink diagnostics ─────────────────────
  const [runtimeHealth, setRuntimeHealth] = useState<any>(null);
  const [runtimeProbe, setRuntimeProbe] = useState<any>(null);
  const [runtimeProbeError, setRuntimeProbeError] = useState("");
  const [runtimeLoading, setRuntimeLoading] = useState(false);
  const [probeKindFilter, setProbeKindFilter] = useState<string>("all");

  const loadOpenId = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!silent) setOpenIdLoading(true);
      try {
        const data = await apiRequest<any>("ops/openid/overview", undefined, {
          forceRefresh,
          onMeta: (m) => setSnapshotMeta((prev) => ({ ...prev, openid: m })),
        });
        setOpenIdOps(data);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setOpenIdLoading(false);
      }
    },
    [message],
  );

  const loadMaint = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!silent) setMaintLoading(true);
      try {
        const data = await apiRequest<any>("ops/maintenance/status", undefined, {
          forceRefresh,
          onMeta: (m) => setSnapshotMeta((prev) => ({ ...prev, maintenance: m })),
        });
        setMaintData(data);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setMaintLoading(false);
      }
    },
    [message],
  );

  const loadPriconne = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!silent) setPcrLoading(true);
      try {
        const data = await apiRequest<any>("ops/priconne/status", undefined, {
          forceRefresh,
          onMeta: (m) => setSnapshotMeta((prev) => ({ ...prev, priconne: m })),
        });
        setPcrStatus(data);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setPcrLoading(false);
      }
    },
    [message],
  );

  const loadArena = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!silent) setArenaLoading(true);
      try {
        const data = await apiRequest<any>("ops/arena/status", undefined, {
          forceRefresh,
          onMeta: (m) => setSnapshotMeta((prev) => ({ ...prev, arena: m })),
        });
        setArenaStatus(data);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setArenaLoading(false);
      }
    },
    [message],
  );

  const loadRuntime = useCallback(
    async (silent = false) => {
      if (!silent) setRuntimeLoading(true);
      try {
        const [healthRes, probeRes] = await Promise.allSettled([
          apiRequest<any>("health", undefined, { silentAuth: true }),
          apiRequest<any>("ops/runtime/probe?limit=100"),
        ]);
        if (healthRes.status === "fulfilled") {
          setRuntimeHealth(healthRes.value);
        }
        if (probeRes.status === "fulfilled") {
          setRuntimeProbe(probeRes.value);
          setRuntimeProbeError("");
        } else {
          setRuntimeProbeError(probeRes.reason?.message || "无法获取 Bot 运行期探针数据");
        }
      } finally {
        if (!silent) setRuntimeLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    if (activeTab === "openid") loadOpenId();
    else if (activeTab === "maintenance") loadMaint();
    else if (activeTab === "priconne") loadPriconne();
    else if (activeTab === "arena") loadArena();
    else if (activeTab === "runtime") loadRuntime();
  }, [activeTab, loadOpenId, loadMaint, loadPriconne, loadArena, loadRuntime]);

  useEffect(
    () =>
      onManagementEvent("snapshot", (ev) => {
        if (!ev.modules.includes("ops")) return;
        if (activeTab === "openid") loadOpenId(false, true);
        else if (activeTab === "maintenance") loadMaint(false, true);
        else if (activeTab === "priconne") loadPriconne(false, true);
        else if (activeTab === "arena") loadArena(false, true);
      }),
    [activeTab, loadOpenId, loadMaint, loadPriconne, loadArena],
  );

  useEffect(
    () =>
      onManagementEvent("bot_status", () => {
        if (activeTab === "runtime") {
          loadRuntime(true);
        }
      }),
    [activeTab, loadRuntime],
  );

  const runAction = async (
    key: string,
    path: string,
    body: unknown,
    onSuccess?: (res: any) => void | Promise<void>,
  ) => {
    setBusyKey(key);
    try {
      const res = await apiRequest<any>(`ops/${path}`, body);
      if (res?.message) message.success(res.message);
      await onSuccess?.(res);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setBusyKey("");
    }
  };

  const appOptions = (openIdOps?.online_apps || []).map((id: string) => ({
    value: id,
    label: id,
  }));

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Alert
        type="warning"
        showIcon
        message="超级用户运维中心"
        description="本页替代原私聊超管运维指令。所有破坏性操作（清理会战数据、停止过期监控、重置设备 ID、批量关闭/删除竞技场绑定）均采用两步「预览 → 二次确认」机制防止误操作。"
      />

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: "openid",
            label: (
              <Space size={6}>
                <SwapOutlined />
                <span>OpenID 路由与核验</span>
              </Space>
            ),
            children: (
              <Space direction="vertical" size={16} style={{ width: "100%" }}>
                <Card
                  title="已核验群投递路由（/openid route）"
                  extra={
                    <Space size={6}>
                      <SnapshotStatusTag meta={snapshotMeta.openid ?? null} />
                      <Button
                        size="small"
                        icon={<ReloadOutlined />}
                        loading={openIdLoading}
                        onClick={() => loadOpenId(true)}
                      >
                        刷新
                      </Button>
                    </Space>
                  }
                >
                  <Table
                    rowKey="id"
                    size="small"
                    loading={openIdLoading && !openIdOps}
                    pagination={{ pageSize: 10 }}
                    scroll={{ x: "max-content" }}
                    dataSource={openIdOps?.routes || []}
                    columns={[
                      {
                        title: "群名称 / 旧 QQ 群号",
                        dataIndex: "legacy_group",
                        render: (v: string | null, row: any) => {
                          const gName = directory.groupName(row.group_openid, v);
                          return (
                            <div>
                              {gName ? <Text strong>{gName}</Text> : null}
                              <div>
                                {v ? (
                                  <Text
                                    strong={!gName}
                                    type={gName ? "secondary" : undefined}
                                    className="dr-mono"
                                    style={gName ? { fontSize: 12 } : undefined}
                                  >
                                    {v}
                                  </Text>
                                ) : (
                                  <Text type="secondary">未关联旧群</Text>
                                )}
                              </div>
                            </div>
                          );
                        },
                      },
                      {
                        title: "官方 AppID",
                        dataIndex: "app_id",
                        render: (v: string) => <Text className="dr-mono">{v}</Text>,
                      },
                      {
                        title: "Group OpenID",
                        dataIndex: "group_openid",
                        render: (v: string) => (
                          <Text copyable={{ text: v }} className="dr-mono">
                            {shortUuid(v)}
                          </Text>
                        ),
                      },
                      {
                        title: "在群状态",
                        dataIndex: "official_present",
                        render: (v: boolean) =>
                          v ? <Tag color="success">在群</Tag> : <Tag color="default">已离开</Tag>,
                      },
                      {
                        title: "当前投递端",
                        key: "delivery",
                        render: (_: any, row: any) => (
                          <Space size={4}>
                            <Tag color={row.delivery === "qq" ? "blue" : "purple"}>
                              配置：{row.delivery}
                            </Tag>
                            {row.effective_delivery !== row.delivery ? (
                              <Tag color="warning">实际：{row.effective_delivery}</Tag>
                            ) : null}
                          </Space>
                        ),
                      },
                      {
                        title: "切换投递端",
                        key: "switch",
                        render: (_: any, row: any) =>
                          row.legacy_group ? (
                            <Space wrap>
                              <Button
                                size="small"
                                type={row.delivery === "qq" ? "primary" : "default"}
                                loading={busyKey === `route:${row.id}:qq`}
                                onClick={() =>
                                  runAction(
                                    `route:${row.id}:qq`,
                                    "openid/route",
                                    {
                                      app_id: row.app_id,
                                      legacy_group: row.legacy_group,
                                      delivery: "qq",
                                    },
                                    loadOpenId,
                                  )
                                }
                              >
                                切到 qq
                              </Button>
                              <Button
                                size="small"
                                type={row.delivery === "onebot" ? "primary" : "default"}
                                loading={busyKey === `route:${row.id}:onebot`}
                                onClick={() =>
                                  runAction(
                                    `route:${row.id}:onebot`,
                                    "openid/route",
                                    {
                                      app_id: row.app_id,
                                      legacy_group: row.legacy_group,
                                      delivery: "onebot",
                                    },
                                    loadOpenId,
                                  )
                                }
                              >
                                切到 onebot
                              </Button>
                            </Space>
                          ) : (
                            <Text type="secondary">—</Text>
                          ),
                      },
                    ]}
                  />
                </Card>

                <Card title="待处理人工核验申请队列（参考视图）">
                  {(openIdOps?.pending_requests?.length || 0) > 0 ? (
                    <Table
                      rowKey={(r: any, idx?: number) => `${r.kind}-${r.legacy}-${idx}`}
                      size="small"
                      pagination={false}
                      scroll={{ x: "max-content" }}
                      dataSource={openIdOps?.pending_requests || []}
                      columns={[
                        {
                          title: "类型",
                          dataIndex: "kind",
                          render: (v: string) =>
                            v === "offline-group" ? (
                              <Tag color="geekblue">离线群核验</Tag>
                            ) : (
                              <Tag color="gold">旧 QQ 人工认领</Tag>
                            ),
                        },
                        { title: "AppID", dataIndex: "app_id" },
                        {
                          title: "申请旧号",
                          dataIndex: "legacy",
                          render: (v: string) => <Text strong className="dr-mono">{v}</Text>,
                        },
                        {
                          title: "目标 OpenID",
                          dataIndex: "target_scope",
                          render: (v: string) => <Text className="dr-mono">{shortUuid(v)}</Text>,
                        },
                        {
                          title: "剩余有效期",
                          dataIndex: "expires_in",
                          render: (s: number) => `${Math.ceil(s / 60)} 分钟`,
                        },
                      ]}
                    />
                  ) : (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前没有待处理的人工核验申请" />
                  )}
                </Card>

                <Row gutter={[16, 16]}>
                  <Col xs={24} lg={12}>
                    <Card title="批准离线群核验（/openid group-approve）">
                      <Form
                        form={approveForm}
                        layout="vertical"
                        requiredMark={false}
                        onFinish={(values) =>
                          runAction("openid:approve", "openid/group-approve", values, () => {
                            approveForm.resetFields();
                            loadOpenId();
                          })
                        }
                      >
                        <Form.Item
                          label="官方 Bot AppID"
                          name="app_id"
                          rules={[{ required: true, message: "请填写官方 Bot AppID" }]}
                        >
                          <AutoComplete options={appOptions} placeholder="选择或输入官方 AppID" />
                        </Form.Item>
                        <Form.Item
                          label="核验申请号"
                          name="code"
                          rules={[{ required: true, message: "请输入群主提供的申请号" }]}
                        >
                          <Input placeholder="/openid group-request 生成的申请号" className="dr-mono" />
                        </Form.Item>
                        <Form.Item
                          label="核验通过的旧 QQ 群号"
                          name="legacy_group"
                          rules={[{ required: true, message: "请输入旧群号" }]}
                        >
                          <Input placeholder="数字 QQ 群号" />
                        </Form.Item>
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={busyKey === "openid:approve"}
                        >
                          批准并生效
                        </Button>
                      </Form>
                    </Card>
                  </Col>

                  <Col xs={24} lg={12}>
                    <Card title="签发旧 QQ 人工核验码（/openid issue）">
                      <Form
                        form={issueForm}
                        layout="vertical"
                        requiredMark={false}
                        onFinish={(values) =>
                          runAction("openid:issue", "openid/issue-recovery", values, (res) => {
                            issueForm.resetFields();
                            setIssuedRecovery({
                              confirm_code: res.confirm_code,
                              command: res.command,
                            });
                            loadOpenId();
                          })
                        }
                      >
                        <Form.Item
                          label="官方 Bot AppID"
                          name="app_id"
                          rules={[{ required: true, message: "请填写官方 Bot AppID" }]}
                        >
                          <AutoComplete options={appOptions} placeholder="选择或输入官方 AppID" />
                        </Form.Item>
                        <Form.Item
                          label="用户提供的申请号"
                          name="code"
                          rules={[{ required: true, message: "请输入申请号" }]}
                        >
                          <Input placeholder="/openid recover 生成的申请号" className="dr-mono" />
                        </Form.Item>
                        <Form.Item
                          label="核验通过的旧 QQ 号"
                          name="legacy_qq"
                          rules={[{ required: true, message: "请输入旧 QQ 号" }]}
                        >
                          <Input placeholder="数字旧 QQ 号" />
                        </Form.Item>
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={busyKey === "openid:issue"}
                        >
                          签发确认指令
                        </Button>
                      </Form>

                      {issuedRecovery ? (
                        <Alert
                          style={{ marginTop: 14 }}
                          type="success"
                          showIcon
                          message="请将以下确认命令通过已核验通道交付给用户（10 分钟内有效）"
                          description={
                            <Space wrap style={{ marginTop: 6 }}>
                              <Text code className="dr-mono">
                                {issuedRecovery.command}
                              </Text>
                              <Button
                                size="small"
                                icon={<CopyOutlined />}
                                onClick={async () => {
                                  await copyText(issuedRecovery.command);
                                  message.success("已复制确认命令");
                                }}
                              >
                                复制命令
                              </Button>
                            </Space>
                          }
                        />
                      ) : null}
                    </Card>
                  </Col>
                </Row>
              </Space>
            ),
          },
          {
            key: "maintenance",
            label: (
              <Space size={6}>
                <DatabaseOutlined />
                <span>曲库、缓存与花名册</span>
              </Space>
            ),
            children: (
              <Row gutter={[16, 16]}>
                <Col xs={24} lg={12}>
                  <Card
                    title="音游曲库同步与图片缓存"
                    loading={maintLoading && !maintData}
                    extra={
                      <Space size={6}>
                        <SnapshotStatusTag meta={snapshotMeta.maintenance ?? null} />
                        <Button
                          size="small"
                          icon={<ReloadOutlined />}
                          loading={maintLoading}
                          onClick={() => loadMaint(true)}
                        >
                          刷新状态
                        </Button>
                      </Space>
                    }
                  >
                    <Space direction="vertical" size={14} style={{ width: "100%" }}>
                      <Descriptions column={1} size="small" bordered>
                        <Descriptions.Item label="曲库同步状态">
                          {maintData?.catalog_status || "—"}
                        </Descriptions.Item>
                        <Descriptions.Item label="Embedding 缓存">
                          {maintData?.embedding?.exists ? (
                            <Space wrap size={4}>
                              <Tag color="success">已就绪</Tag>
                              {Object.entries(maintData?.embedding?.songs || {}).map(([g, cnt]) => (
                                <Tag key={g}>
                                  {g}: {String(cnt)} 首
                                </Tag>
                              ))}
                            </Space>
                          ) : (
                            <Tag>未生成</Tag>
                          )}
                        </Descriptions.Item>
                      </Descriptions>

                      <Space wrap>
                        <Button
                          type="primary"
                          icon={<ReloadOutlined />}
                          loading={busyKey === "maint:catalog"}
                          onClick={() =>
                            runAction("maint:catalog", "maintenance/catalog-refresh", {}, loadMaint)
                          }
                        >
                          后台刷新曲库（/admin.update）
                        </Button>
                        <Popconfirm
                          title="确认清除所有音游图片与模板缓存？"
                          onConfirm={() =>
                            runAction("maint:clean", "maintenance/cache-clean", {})
                          }
                        >
                          <Button
                            icon={<ClearOutlined />}
                            loading={busyKey === "maint:clean"}
                          >
                            清理图片缓存（/admin.clean）
                          </Button>
                        </Popconfirm>
                      </Space>
                    </Space>
                  </Card>
                </Col>

                <Col xs={24} lg={12}>
                  <Card title="公主连结角色花名册维护" loading={maintLoading && !maintData}>
                    <Space direction="vertical" size={14} style={{ width: "100%" }}>
                      <Descriptions column={1} size="small" bordered>
                        <Descriptions.Item label="花名册更新状态">
                          {maintData?.roster_status || "—"}
                        </Descriptions.Item>
                      </Descriptions>
                      <Button
                        type="primary"
                        icon={<ThunderboltOutlined />}
                        loading={busyKey === "maint:roster"}
                        onClick={() =>
                          runAction("maint:roster", "maintenance/roster-refresh", {}, loadMaint)
                        }
                      >
                        后台更新花名册
                      </Button>
                    </Space>
                  </Card>
                </Col>
              </Row>
            ),
          },
          {
            key: "priconne",
            label: (
              <Space size={6}>
                <SafetyCertificateOutlined />
                <span>公主连结会战运维</span>
              </Space>
            ),
            children: (
              <Row gutter={[16, 16]}>
                <Col xs={24} lg={12}>
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card
                      title="旧登录入口过码模式（自动报刀过码）"
                      loading={pcrLoading && !pcrStatus}
                      extra={
                        <Space size={6}>
                          <SnapshotStatusTag meta={snapshotMeta.priconne ?? null} />
                          <Button
                            size="small"
                            icon={<ReloadOutlined />}
                            loading={pcrLoading}
                            onClick={() => loadPriconne(true)}
                          >
                            刷新
                          </Button>
                        </Space>
                      }
                    >
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Descriptions column={1} size="small" bordered>
                          <Descriptions.Item label="当前模式">
                            <Tag color={pcrStatus?.captcha_auto ? "blue" : "orange"}>
                              {pcrStatus?.mode_label || "—"}
                            </Tag>
                          </Descriptions.Item>
                          <Descriptions.Item label="各 Bot 待本人验证数">
                            {pcrStatus?.pending_challenges_total ?? 0} 项
                          </Descriptions.Item>
                        </Descriptions>
                        <Space align="center" wrap>
                          <Text>切换模式：</Text>
                          <Segmented
                            value={pcrStatus?.captcha_auto ? "auto" : "manual"}
                            disabled={busyKey === "pcr:mode"}
                            options={[
                              { label: "自动优先", value: "auto" },
                              { label: "手动过码", value: "manual" },
                            ]}
                            onChange={(val) =>
                              runAction(
                                "pcr:mode",
                                "priconne/captcha-mode",
                                { mode: String(val) },
                                loadPriconne,
                              )
                            }
                          />
                        </Space>
                      </Space>
                    </Card>

                    <Card title="过期未恢复监控清理与掉线提醒（提醒掉线）">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Paragraph type="secondary" style={{ marginBottom: 0 }}>
                          先预览已过期且未恢复的出刀监控，确认无误后停止并向对应群发送掉线提醒。
                        </Paragraph>
                        <Button
                          loading={busyKey === "pcr:unrestored:preview"}
                          onClick={() =>
                            runAction("pcr:unrestored:preview", "priconne/unrestored/preview", {}, (res) => {
                              setUnrestoredPreview(res);
                              if (!res.count) message.info("当前没有过期且未恢复的出刀监控");
                            })
                          }
                        >
                          第一步：预览过期监控
                        </Button>

                        {unrestoredPreview ? (
                          <Alert
                            type={unrestoredPreview.count > 0 ? "warning" : "success"}
                            showIcon
                            message={
                              unrestoredPreview.count > 0
                                ? `检测到 ${unrestoredPreview.count} 个过期未恢复监控`
                                : "当前没有过期未恢复监控"
                            }
                            description={
                              unrestoredPreview.count > 0 ? (
                                <Space direction="vertical" size={8} style={{ width: "100%", marginTop: 6 }}>
                                  {(unrestoredPreview.items || []).map((item: any) => {
                                    const gName = directory.groupName(item.room);
                                    return (
                                      <Text key={item.room} className="dr-mono">
                                        • {gName ? `${gName} (${shortUuid(item.room)})` : `群 ${shortUuid(item.room)}`}（期数 {item.period}）
                                      </Text>
                                    );
                                  })}
                                  <Button
                                    danger
                                    type="primary"
                                    loading={busyKey === "pcr:unrestored:stop"}
                                    onClick={() =>
                                      runAction(
                                        "pcr:unrestored:stop",
                                        "priconne/unrestored/stop",
                                        { confirm_token: unrestoredPreview.confirm_token },
                                        () => setUnrestoredPreview(null),
                                      )
                                    }
                                  >
                                    第二步：确认停止并发送掉线提醒
                                  </Button>
                                </Space>
                              ) : null
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>
                  </Space>
                </Col>

                <Col xs={24} lg={12}>
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card title="清理单群会战数据（启用肃正协议）">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Space.Compact style={{ width: "100%" }}>
                          <Input
                            value={cleanupRoom}
                            onChange={(e) => setCleanupRoom(e.target.value)}
                            placeholder="输入目标群 UUID"
                            className="dr-mono"
                          />
                          <Button
                            loading={busyKey === "pcr:cleanup:preview"}
                            onClick={() => {
                              if (!cleanupRoom.trim()) {
                                message.warning("请输入目标群 UUID");
                                return;
                              }
                              runAction(
                                "pcr:cleanup:preview",
                                "priconne/cleanup/preview",
                                { room: cleanupRoom.trim() },
                                (res) => {
                                  setCleanupPreview(res);
                                  if (!res.confirm_token) {
                                    message.info("该群没有可清理的会战数据");
                                  }
                                },
                              );
                            }}
                          >
                            第一步：预览清理范围
                          </Button>
                        </Space.Compact>

                        {cleanupPreview ? (
                          <Alert
                            type={cleanupPreview.confirm_token ? "error" : "info"}
                            showIcon
                            icon={<WarningOutlined />}
                            message={`群 ${cleanupPreview.room}`}
                            description={
                              <Space direction="vertical" size={8} style={{ width: "100%", marginTop: 6 }}>
                                <Text>
                                  战绩 {cleanupPreview.records} 条 · 登记与 SL{" "}
                                  {cleanupPreview.registrations} 条 · 提醒 {cleanupPreview.reminders} 条
                                </Text>
                                {cleanupPreview.confirm_token ? (
                                  <Button
                                    danger
                                    type="primary"
                                    icon={<DeleteOutlined />}
                                    loading={busyKey === "pcr:cleanup:confirm"}
                                    onClick={() =>
                                      runAction(
                                        "pcr:cleanup:confirm",
                                        "priconne/cleanup/confirm",
                                        { confirm_token: cleanupPreview.confirm_token },
                                        () => setCleanupPreview(null),
                                      )
                                    }
                                  >
                                    第二步：确认永久清理该群会战数据
                                  </Button>
                                ) : null}
                              </Space>
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>

                    <Card title="自动报刀设备 ID 轮换（update_device_id）">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Button
                          loading={busyKey === "pcr:device:preview"}
                          onClick={() =>
                            runAction("pcr:device:preview", "priconne/device-id/preview", {}, setDevicePreview)
                          }
                        >
                          第一步：检查当前设备 ID 状态
                        </Button>
                        {devicePreview ? (
                          <Alert
                            type="warning"
                            showIcon
                            message={
                              devicePreview.exists
                                ? `当前设备文件指纹：${devicePreview.fingerprint}`
                                : "当前尚未生成设备文件"
                            }
                            description={
                              <Button
                                danger
                                style={{ marginTop: 8 }}
                                loading={busyKey === "pcr:device:confirm"}
                                onClick={() =>
                                  runAction(
                                    "pcr:device:confirm",
                                    "priconne/device-id/confirm",
                                    { confirm_token: devicePreview.confirm_token },
                                    () => setDevicePreview(null),
                                  )
                                }
                              >
                                第二步：确认重置设备 ID
                              </Button>
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>
                  </Space>
                </Col>
              </Row>
            ),
          },
          {
            key: "arena",
            label: (
              <Space size={6}>
                <ControlOutlined />
                <span>竞技场 (pcrjjc) 运维</span>
              </Space>
            ),
            children: (
              <Space direction="vertical" size={16} style={{ width: "100%" }}>
                <Card
                  title="竞技场实时负载与上线提醒时段"
                  loading={arenaLoading && !arenaStatus}
                  extra={
                    <Space size={6}>
                      <SnapshotStatusTag meta={snapshotMeta.arena ?? null} />
                      <Button
                        size="small"
                        icon={<ReloadOutlined />}
                        loading={arenaLoading}
                        onClick={() => loadArena(true)}
                      >
                        刷新
                      </Button>
                    </Space>
                  }
                >
                  <Row gutter={[16, 16]}>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="私聊订阅人" value={arenaStatus?.load?.private_users ?? 0} />
                    </Col>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="私聊绑定 UID" value={arenaStatus?.load?.private_uids ?? 0} />
                    </Col>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="群聊订阅人" value={arenaStatus?.load?.group_users ?? 0} />
                    </Col>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="群聊绑定 UID" value={arenaStatus?.load?.group_uids ?? 0} />
                    </Col>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="昨日推送" value={arenaStatus?.load?.yesterday_notice ?? 0} />
                    </Col>
                    <Col xs={12} sm={8} md={4}>
                      <Statistic title="今日推送" value={arenaStatus?.load?.today_notice ?? 0} />
                    </Col>
                  </Row>

                  <Divider />

                  <Space direction="vertical" size={10} style={{ width: "100%" }}>
                    <Text>
                      当前一级上线提醒时段（北京时间 {arenaStatus?.login_window?.day || "—"}）：
                      <Tag color="blue" style={{ marginInlineStart: 8 }}>
                        {arenaStatus?.login_window?.text || "—"}
                      </Tag>
                    </Text>
                    <Space.Compact style={{ width: "100%", maxWidth: 460 }}>
                      <Input
                        value={windowInput}
                        onChange={(e) => setWindowInput(e.target.value)}
                        placeholder="例如 08:00-23:00 或 关闭 / 恢复默认"
                      />
                      <Button
                        type="primary"
                        loading={busyKey === "arena:window"}
                        onClick={() => {
                          if (!windowInput.trim()) {
                            message.warning("请输入时段表达式");
                            return;
                          }
                          runAction(
                            "arena:window",
                            "arena/login-window",
                            { window: windowInput.trim() },
                            () => {
                              setWindowInput("");
                              loadArena();
                            },
                          );
                        }}
                      >
                        更新时段
                      </Button>
                    </Space.Compact>
                  </Space>
                </Card>

                <Row gutter={[16, 16]}>
                  <Col xs={24} lg={12}>
                    <Card title="全实例批量关闭订阅提醒">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Space wrap>
                          <Button
                            loading={busyKey === "arena:bulk:private"}
                            onClick={() =>
                              runAction("arena:bulk:private", "arena/bulk/preview", { action: "private" }, (res) => {
                                setBulkPreview(res);
                                if (!res.subscribers) message.info("当前没有开启私聊推送的订阅");
                              })
                            }
                          >
                            预览关闭全实例私聊推送
                          </Button>
                          <Button
                            loading={busyKey === "arena:bulk:rises"}
                            onClick={() =>
                              runAction("arena:bulk:rises", "arena/bulk/preview", { action: "rises" }, (res) => {
                                setBulkPreview(res);
                                if (!res.subscribers) message.info("当前没有开启排名上升提醒的订阅");
                              })
                            }
                          >
                            预览关闭全实例排名上升
                          </Button>
                        </Space>

                        {bulkPreview ? (
                          <Alert
                            type={bulkPreview.subscribers > 0 ? "warning" : "success"}
                            showIcon
                            message={
                              bulkPreview.action === "private"
                                ? "批量关闭私聊推送预览"
                                : "批量关闭排名上升预览"
                            }
                            description={
                              <Space direction="vertical" size={8} style={{ marginTop: 6 }}>
                                <Text>
                                  将影响 {bulkPreview.subscribers} 位订阅人、{bulkPreview.entries} 条订阅。
                                </Text>
                                {bulkPreview.confirm_token ? (
                                  <Button
                                    danger
                                    type="primary"
                                    loading={busyKey === "arena:bulk:confirm"}
                                    onClick={() =>
                                      runAction(
                                        "arena:bulk:confirm",
                                        "arena/bulk/confirm",
                                        { confirm_token: bulkPreview.confirm_token },
                                        () => {
                                          setBulkPreview(null);
                                          loadArena();
                                        },
                                      )
                                    }
                                  >
                                    确认应用全实例变更
                                  </Button>
                                ) : null}
                              </Space>
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>
                  </Col>

                  <Col xs={24} lg={12}>
                    <Card title="按用户删除竞技场绑定（pcrjjc删除绑定）">
                      <Space direction="vertical" size={12} style={{ width: "100%" }}>
                        <Space.Compact style={{ width: "100%" }}>
                          <Input
                            value={removeTarget}
                            onChange={(e) => setRemoveTarget(e.target.value)}
                            placeholder="输入目标 QQ 号或用户 UUID"
                          />
                          <Button
                            loading={busyKey === "arena:remove:preview"}
                            onClick={() => {
                              if (!removeTarget.trim()) {
                                message.warning("请输入目标 QQ 号或用户 UUID");
                                return;
                              }
                              runAction(
                                "arena:remove:preview",
                                "arena/remove/preview",
                                { target: removeTarget.trim() },
                                setRemovePreview,
                              );
                            }}
                          >
                            第一步：预览
                          </Button>
                        </Space.Compact>

                        {removePreview ? (
                          <Alert
                            type="error"
                            showIcon
                            message={`待删除用户：${removePreview.owner}`}
                            description={
                              <Space direction="vertical" size={8} style={{ marginTop: 6 }}>
                                <Text>将删除该用户的 {removePreview.entries} 条竞技场订阅。</Text>
                                <Button
                                  danger
                                  type="primary"
                                  icon={<DeleteOutlined />}
                                  loading={busyKey === "arena:remove:confirm"}
                                  onClick={() =>
                                    runAction(
                                      "arena:remove:confirm",
                                      "arena/remove/confirm",
                                      { confirm_token: removePreview.confirm_token },
                                      () => {
                                        setRemovePreview(null);
                                        setRemoveTarget("");
                                        loadArena();
                                      },
                                    )
                                  }
                                >
                                  第二步：确认删除绑定
                                </Button>
                              </Space>
                            }
                          />
                        ) : null}
                      </Space>
                    </Card>
                  </Col>
                </Row>
              </Space>
            ),
          },
          {
            key: "runtime",
            label: (
              <Space size={6}>
                <DashboardOutlined />
                <span>运行探针与连接</span>
              </Space>
            ),
            children: (() => {
              const uplink = runtimeHealth?.uplink || {};
              const connected = Boolean(runtimeHealth?.bot_online ?? uplink.connected);
              const counters = runtimeProbe?.counters || {};
              const peaks = runtimeProbe?.peaks || {};
              const allEvents: any[] = Array.isArray(runtimeProbe?.recent_events)
                ? runtimeProbe.recent_events
                : [];
              const filteredEvents =
                probeKindFilter === "all"
                  ? allEvents
                  : allEvents.filter((ev) => ev?.kind === probeKindFilter);
              const topTasksList = String(runtimeProbe?.top_tasks || "")
                .split(",")
                .map((s) => s.trim())
                .filter(Boolean);

              return (
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Card
                    title="Web ↔ Bot Uplink 连接诊断"
                    loading={runtimeLoading && !runtimeHealth}
                    extra={
                      <Space wrap size={8}>
                        <Button
                          size="small"
                          icon={<CopyOutlined />}
                          onClick={async () => {
                            const report = JSON.stringify(
                              { health: runtimeHealth, runtime_probe: runtimeProbe },
                              null,
                              2,
                            );
                            try {
                              await copyText(report);
                              message.success("已复制连接与运行探针 JSON 报告");
                            } catch {
                              message.warning("复制失败，请检查浏览器剪贴板权限");
                            }
                          }}
                        >
                          复制 JSON 报告
                        </Button>
                        <Button
                          size="small"
                          icon={<ReloadOutlined />}
                          loading={runtimeLoading}
                          onClick={() => loadRuntime(false)}
                        >
                          刷新
                        </Button>
                      </Space>
                    }
                  >
                    <Space direction="vertical" size={14} style={{ width: "100%" }}>
                      <Row gutter={[12, 12]}>
                        <Col xs={12} sm={8} lg={4}>
                          <Card size="small">
                            <Statistic
                              title="连接状态"
                              value={connected ? "在线" : "离线"}
                              prefix={<Badge status={connected ? "success" : "warning"} />}
                              valueStyle={{
                                fontSize: 18,
                                color: connected ? "#10a976" : "#fa8c16",
                              }}
                            />
                          </Card>
                        </Col>
                        <Col xs={12} sm={8} lg={4}>
                          <Card size="small">
                            <Statistic
                              title="心跳 RTT"
                              value={uplink.last_rtt_ms != null ? uplink.last_rtt_ms : "—"}
                              suffix={uplink.last_rtt_ms != null ? "ms" : ""}
                              valueStyle={{ fontSize: 18 }}
                            />
                          </Card>
                        </Col>
                        <Col xs={12} sm={8} lg={4}>
                          <Card size="small">
                            <Statistic
                              title="进行中 RPC"
                              value={uplink.pending_rpcs ?? 0}
                              valueStyle={{ fontSize: 18 }}
                            />
                          </Card>
                        </Col>
                        <Col xs={12} sm={12} lg={6}>
                          <Card size="small">
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              建立连接时间
                            </Text>
                            <div style={{ marginTop: 4 }}>
                              <Text strong className="dr-mono" style={{ fontSize: 12 }}>
                                {uplink.connected_at ? formatDateTime(uplink.connected_at) : "—"}
                              </Text>
                            </div>
                          </Card>
                        </Col>
                        <Col xs={24} sm={12} lg={6}>
                          <Card size="small">
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              最近心跳 Pong
                            </Text>
                            <div style={{ marginTop: 4 }}>
                              <Text strong className="dr-mono" style={{ fontSize: 12 }}>
                                {uplink.last_pong_at ? formatDateTime(uplink.last_pong_at) : "—"}
                              </Text>
                            </div>
                          </Card>
                        </Col>
                      </Row>

                      <Descriptions column={1} size="small" bordered>
                        <Descriptions.Item label="Bot 已上报模块">
                          {Array.isArray(uplink.modules) && uplink.modules.length ? (
                            <Space wrap size={[4, 4]}>
                              {uplink.modules.map((mod: string) => (
                                <Tag key={mod} color="blue" style={{ marginInlineEnd: 0 }}>
                                  {mod}
                                </Tag>
                              ))}
                            </Space>
                          ) : (
                            <Text type="secondary">尚未上报（Bot 离线或旧版本镜像）</Text>
                          )}
                        </Descriptions.Item>
                      </Descriptions>
                    </Space>
                  </Card>

                  <Card
                    title="Bot 进程运行期性能探针"
                    loading={runtimeLoading && !runtimeProbe && !runtimeProbeError}
                  >
                    {runtimeProbeError && !runtimeProbe ? (
                      <Alert
                        type="warning"
                        showIcon
                        message={runtimeProbeError}
                        description="请确认 Bot 已在线且已更新至包含 runtime/probe 接口的版本。"
                      />
                    ) : (
                      <Space direction="vertical" size={16} style={{ width: "100%" }}>
                        {runtimeProbeError ? (
                          <Alert type="warning" showIcon message={runtimeProbeError} />
                        ) : null}

                        <Row gutter={[12, 12]}>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Statistic
                                title="事件循环卡顿"
                                value={counters.loop_lag ?? 0}
                                suffix="次"
                                valueStyle={
                                  (counters.loop_lag ?? 0) > 0 ? { color: "#fa8c16" } : undefined
                                }
                              />
                              <Text type="secondary" style={{ fontSize: 11 }}>
                                峰值 {peaks.max_loop_lag_ms ?? 0} ms
                              </Text>
                            </Card>
                          </Col>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Statistic
                                title="主线程阻塞抓栈"
                                value={counters.loop_stall ?? 0}
                                suffix="次"
                                valueStyle={
                                  (counters.loop_stall ?? 0) > 0 ? { color: "#ff4d4f" } : undefined
                                }
                              />
                              <Text type="secondary" style={{ fontSize: 11 }}>
                                峰值 {peaks.max_stall_ms ?? 0} ms
                              </Text>
                            </Card>
                          </Col>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Statistic
                                title="线程池拥塞"
                                value={counters.threadpool_lag ?? 0}
                                suffix="次"
                                valueStyle={
                                  (counters.threadpool_lag ?? 0) > 0
                                    ? { color: "#fa541c" }
                                    : undefined
                                }
                              />
                              <Text type="secondary" style={{ fontSize: 11 }}>
                                峰值 {peaks.max_threadpool_queue_ms ?? 0} ms
                              </Text>
                            </Card>
                          </Col>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Statistic
                                title="慢快照 / 慢 RPC"
                                value={`${counters.snapshot_slow ?? 0} / ${counters.rpc_slow ?? 0}`}
                                valueStyle={{ fontSize: 20 }}
                              />
                              <Text type="secondary" style={{ fontSize: 11 }}>
                                峰值 {peaks.max_snapshot_ms ?? 0} / {peaks.max_rpc_ms ?? 0} ms
                              </Text>
                            </Card>
                          </Col>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Statistic
                                title="当前活跃协程"
                                value={runtimeProbe?.current_tasks_total ?? 0}
                                suffix="个"
                              />
                              <Text type="secondary" style={{ fontSize: 11 }}>
                                运行 {formatUptime(runtimeProbe?.uptime_seconds)}
                              </Text>
                            </Card>
                          </Col>
                          <Col xs={12} sm={8} lg={4}>
                            <Card size="small">
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                JSONL 持久化落盘
                              </Text>
                              <div style={{ marginTop: 6 }}>
                                {runtimeProbe?.log_file ? (
                                  <Tag color="success">已启用</Tag>
                                ) : (
                                  <Tag>未启用</Tag>
                                )}
                              </div>
                              <Text
                                type="secondary"
                                className="dr-mono"
                                style={{ fontSize: 11, wordBreak: "break-all" }}
                              >
                                {runtimeProbe?.log_file || "配置 PERF_PROBE_LOG_PATH 启用"}
                              </Text>
                            </Card>
                          </Col>
                        </Row>

                        <Descriptions column={{ xs: 1, lg: 2 }} size="small" bordered>
                          <Descriptions.Item label="探针启动时间">
                            <Text className="dr-mono" style={{ fontSize: 12 }}>
                              {runtimeProbe?.started_at
                                ? formatDateTime(runtimeProbe.started_at)
                                : "—"}
                            </Text>
                          </Descriptions.Item>
                          <Descriptions.Item label="告警阈值">
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {runtimeProbe?.thresholds
                                ? `Loop≥${runtimeProbe.thresholds.loop_lag_ms}ms · Stall≥${runtimeProbe.thresholds.stall_stack_ms}ms · Pool≥${runtimeProbe.thresholds.threadpool_lag_ms}ms · Snapshot≥${runtimeProbe.thresholds.snapshot_slow_ms}ms · RPC≥${runtimeProbe.thresholds.rpc_slow_ms}ms`
                                : "—"}
                            </Text>
                          </Descriptions.Item>
                          <Descriptions.Item label="当前 Top 活跃协程" span={2}>
                            {topTasksList.length ? (
                              <Space wrap size={[4, 4]}>
                                {topTasksList.map((item) => (
                                  <Tag key={item} className="dr-mono" style={{ marginInlineEnd: 0 }}>
                                    {item}
                                  </Tag>
                                ))}
                              </Space>
                            ) : (
                              <Text type="secondary">—</Text>
                            )}
                          </Descriptions.Item>
                        </Descriptions>

                        <div
                          style={{
                            display: "flex",
                            flexWrap: "wrap",
                            justifyContent: "space-between",
                            alignItems: "center",
                            gap: 8,
                          }}
                        >
                          <Segmented
                            size="small"
                            value={probeKindFilter}
                            onChange={(v) => setProbeKindFilter(String(v))}
                            options={[
                              { label: `全部（${allEvents.length}）`, value: "all" },
                              { label: `卡顿（${counters.loop_lag ?? 0}）`, value: "loop_lag" },
                              { label: `抓栈（${counters.loop_stall ?? 0}）`, value: "loop_stall" },
                              {
                                label: `线程池（${counters.threadpool_lag ?? 0}）`,
                                value: "threadpool_lag",
                              },
                              {
                                label: `慢快照（${counters.snapshot_slow ?? 0}）`,
                                value: "snapshot_slow",
                              },
                              { label: `慢 RPC（${counters.rpc_slow ?? 0}）`, value: "rpc_slow" },
                            ]}
                          />
                        </div>

                        <Table
                          size="small"
                          rowKey={(r, idx) => `${r.ts || idx}-${r.kind || ""}-${idx}`}
                          pagination={{ pageSize: 15, hideOnSinglePage: true }}
                          scroll={{ x: "max-content" }}
                          dataSource={filteredEvents}
                          locale={{ emptyText: "启动以来尚未记录到性能告警事件" }}
                          columns={[
                            {
                              title: "时间",
                              dataIndex: "ts",
                              width: 165,
                              render: (v: string) => (
                                <Text className="dr-mono" style={{ fontSize: 12 }}>
                                  {v ? formatDateTime(v) : "—"}
                                </Text>
                              ),
                            },
                            {
                              title: "类型",
                              dataIndex: "kind",
                              width: 120,
                              render: (k: string) => {
                                const meta = PROBE_KIND_META[k] || {
                                  label: k,
                                  color: "default",
                                };
                                return (
                                  <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                                    {meta.label}
                                  </Tag>
                                );
                              },
                            },
                            {
                              title: "耗时",
                              key: "duration",
                              width: 150,
                              render: (_, ev) => (
                                <Text strong className="dr-mono" style={{ fontSize: 12 }}>
                                  {formatProbeDuration(ev)}
                                </Text>
                              ),
                            },
                            {
                              title: "详情 / 现场堆栈",
                              key: "detail",
                              render: (_, ev) => {
                                const detail = formatProbeDetail(ev);
                                return (
                                  <Text
                                    copyable={{ text: detail }}
                                    className="dr-mono"
                                    style={{
                                      fontSize: 11,
                                      whiteSpace: "pre-wrap",
                                      wordBreak: "break-all",
                                    }}
                                  >
                                    {detail}
                                  </Text>
                                );
                              },
                            },
                          ]}
                        />
                      </Space>
                    )}
                  </Card>
                </Space>
              );
            })(),
          },
        ]}
      />
    </Space>
  );
};
