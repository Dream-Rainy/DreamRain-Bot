import React, { useCallback, useEffect, useState } from "react";
import {
  App as AntdApp,
  AutoComplete,
  Button,
  Card,
  Col,
  Empty,
  Form,
  Input,
  Popconfirm,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  ReloadOutlined,
  SafetyOutlined,
  StopOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { apiRequest, type DataSourceMeta, formatDateTime, shortUuid } from "../api/client";
import { isPlaceholderGroupName, useDirectory } from "../api/directory";
import { onManagementEvent } from "../api/events";
import { SnapshotStatusTag } from "../components/SnapshotStatusTag";
import type { Profile } from "../types";

const { Text } = Typography;

interface PermissionsPageProps {
  profile: Profile;
  onReloadProfile: (force?: boolean) => Promise<void>;
}

function targetId(target: any): string {
  if (!target || typeof target !== "object") return "";
  return String(target.id || target.legacy_qq || target.subject_uuid || "");
}

function targetDetails(target: any): string {
  const details: string[] = [];
  if (target?.legacy_qq) details.push(`QQ ${target.legacy_qq}`);
  if (target?.subject_uuid) details.push(`UUID ${shortUuid(target.subject_uuid)}`);
  return details.join(" · ") || "—";
}

export const PermissionsPage: React.FC<PermissionsPageProps> = ({
  profile,
  onReloadProfile,
}) => {
  const { message } = AntdApp.useApp();
  const directory = useDirectory();
  const [activeTab, setActiveTab] = useState("capabilities");
  const [capScope, setCapScope] = useState<"user" | "group">("group");
  const [overview, setOverview] = useState<any>(null);
  const [snapshotMeta, setSnapshotMeta] = useState<DataSourceMeta | null>(null);
  const [users, setUsers] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string>("");

  const [capForm] = Form.useForm();
  const [groupPluginForm] = Form.useForm();
  const [userPluginForm] = Form.useForm();
  const [blackForm] = Form.useForm();
  const [whiteForm] = Form.useForm();

  const loadOverview = useCallback(
    async (forceRefresh = false, silent = false) => {
      if (!silent) setLoading(true);
      try {
        const data = await apiRequest<any>("permissions/overview", undefined, {
          forceRefresh,
          onMeta: setSnapshotMeta,
        });
        setOverview(data);
      } catch (err: any) {
        if (!silent) message.error(err.message);
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [message],
  );

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ users: any[] }>("admin/users");
      setUsers(Array.isArray(data.users) ? data.users : []);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    if (activeTab === "users") loadUsers();
    else loadOverview();
  }, [activeTab, loadOverview, loadUsers]);

  useEffect(
    () =>
      onManagementEvent("snapshot", (ev) => {
        if (ev.modules.includes("permissions") && activeTab !== "users") {
          loadOverview(false, true);
        }
      }),
    [activeTab, loadOverview],
  );

  const writePermission = async (
    key: string,
    path: string,
    body: unknown,
    okText: string,
    onDone?: () => void,
  ) => {
    setBusyKey(key);
    try {
      await apiRequest(`permissions/${path}`, body);
      message.success(okText);
      onDone?.();
      await onReloadProfile(false);
      await loadOverview();
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setBusyKey("");
    }
  };

  const writeAdmin = async (
    key: string,
    path: string,
    body: unknown,
    okText: string,
    refreshSelf = false,
  ) => {
    setBusyKey(key);
    try {
      await apiRequest(`admin/${path}`, body);
      message.success(okText);
      if (refreshSelf) await onReloadProfile(false);
      await loadUsers();
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setBusyKey("");
    }
  };

  const catalogById: Record<string, { label: string; description: string }> = {};
  for (const item of overview?.capability_catalog || []) {
    catalogById[item.id] = item;
  }

  const capOptions = Array.from(
    new Set([
      ...(overview?.known_capabilities || []),
      ...(overview?.capabilities || []).map((c: any) => c.capability),
      ...(overview?.group_capabilities || []).map((c: any) => c.capability),
    ]),
  )
    .filter(Boolean)
    .map((value: string) => {
      const meta = catalogById[value];
      return {
        value,
        searchText: `${value} ${meta?.label || ""} ${meta?.description || ""}`.toLowerCase(),
        label: meta ? (
          <div>
            <Space size={6}>
              <Text strong className="dr-mono">
                {value}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {meta.label}
              </Text>
            </Space>
            <div>
              <Text type="secondary" style={{ fontSize: 11 }}>
                {meta.description}
              </Text>
            </div>
          </div>
        ) : (
          value
        ),
      };
    });

  const groupOptions = (overview?.groups || []).map((g: any) => ({
    value: String(g.id),
    label: (
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <div>
          <Text strong>{g.name || g.id}</Text>
          <div>
            <Text type="secondary" className="dr-mono" style={{ fontSize: 11 }}>
              {g.id}
              {g.member_count ? ` · ${g.member_count}人` : ""}
            </Text>
          </div>
        </div>
        <Tag color={g.adapter === "onebot" ? "blue" : "cyan"} style={{ marginInlineEnd: 0 }}>
          {g.adapter === "onebot" ? "OneBot" : "QQ 官方"}
        </Tag>
      </div>
    ),
    searchText: `${g.name || ""} ${g.id} ${g.group_openid || ""} ${g.legacy_group || ""}`.toLowerCase(),
  }));

  const groupNameById: Record<string, string> = { ...directory.groups };
  for (const g of overview?.groups || []) {
    const gName = g.name || "";
    if (!gName || isPlaceholderGroupName(gName, g.id)) continue;
    for (const k of [g.id, g.group_openid, g.legacy_group, g.subject_uuid]) {
      if (k) groupNameById[String(k)] = gName;
    }
  }

  const resolveTargetGroupName = (target: any): string => {
    const direct = target?.name;
    if (direct && !isPlaceholderGroupName(direct, targetId(target))) return direct;
    return (
      directory.groupName(
        target?.subject_uuid,
        target?.id,
        target?.legacy_group,
        target?.group_openid,
      ) ||
      groupNameById[targetId(target)] ||
      direct ||
      ""
    );
  };

  const resolveTargetUserName = (target: any): string =>
    directory.userName(target?.subject_uuid, target?.legacy_qq, target?.id);

  const pluginOptions = (overview?.plugins || []).map((p: any) => ({ value: p.id }));

  const capabilityRows: any[] = [];
  for (const entry of overview?.capabilities || []) {
    for (const target of entry.targets || []) {
      capabilityRows.push({
        key: `u:${entry.capability}:${targetId(target)}:${target?.subject_uuid || ""}`,
        capability: entry.capability,
        target,
      });
    }
  }

  const groupCapabilityRows: any[] = [];
  for (const entry of overview?.group_capabilities || []) {
    for (const target of entry.targets || []) {
      groupCapabilityRows.push({
        key: `g:${entry.capability}:${targetId(target)}:${target?.subject_uuid || ""}`,
        capability: entry.capability,
        target,
      });
    }
  }

  return (
    <Card
      title={
        <Space>
          <SafetyOutlined />
          <span>权限与账号管理</span>
        </Space>
      }
      extra={
        <Space>
          {activeTab !== "users" ? <SnapshotStatusTag meta={snapshotMeta} /> : null}
          <Button
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => (activeTab === "users" ? loadUsers() : loadOverview(true))}
          >
            刷新数据
          </Button>
        </Space>
      }
    >
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: "capabilities",
            label: "能力授权",
            children: (
              <Spin spinning={loading && !overview}>
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Card
                    size="small"
                    title="授予页面 / 子页面能力"
                    extra={
                      <Segmented
                        value={capScope}
                        onChange={(v) => {
                          setCapScope(v as "user" | "group");
                          capForm.resetFields(["target"]);
                        }}
                        options={[
                          { label: "按群授予（全群成员继承）", value: "group", icon: <TeamOutlined /> },
                          { label: "按个人授予（指定成员）", value: "user", icon: <UserOutlined /> },
                        ]}
                      />
                    }
                  >
                    <Space direction="vertical" size={10} style={{ width: "100%" }}>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        推荐组合：给目标群授予基础访问能力（如 <Text code>aliases.submit</Text> /{" "}
                        <Text code>tournament.view</Text> / <Text code>clanbattle.view</Text>
                        ），再单独给指定成员授予敏感子页面能力（如 <Text code>aliases.review</Text> /{" "}
                        <Text code>aliases.manage</Text> / <Text code>tournament.admin</Text>）。
                      </Text>
                      <Form
                        form={capForm}
                        layout="vertical"
                        onFinish={(values) => {
                          if (capScope === "group") {
                            return writePermission(
                              "cap-grant",
                              "capabilities/group/grant",
                              {
                                capability: values.capability.trim(),
                                group: values.target.trim(),
                              },
                              "已授予该群全体成员此能力",
                              () => capForm.resetFields(["target"]),
                            );
                          }
                          return writePermission(
                            "cap-grant",
                            "capabilities/grant",
                            {
                              capability: values.capability.trim(),
                              target: values.target.trim(),
                            },
                            "个人能力已授予",
                            () => capForm.resetFields(["target"]),
                          );
                        }}
                      >
                        <Row gutter={[12, 0]} align="top">
                          <Col xs={24} lg={10}>
                            <Form.Item
                              name="capability"
                              label="能力（页面 / 子页面权限）"
                              rules={[{ required: true, message: "请选择或输入能力名" }]}
                            >
                              <AutoComplete
                                options={capOptions}
                                filterOption={(input, option: any) =>
                                  String(option?.searchText || option?.value || "")
                                    .toLowerCase()
                                    .includes(input.toLowerCase())
                                }
                                placeholder="支持中英文搜索，如 别名 / 赛事 / aliases.review"
                              />
                            </Form.Item>
                          </Col>
                          <Col xs={24} lg={10}>
                            <Form.Item
                              name="target"
                              label={
                                capScope === "group"
                                  ? `目标群聊（已发现 ${(overview?.groups || []).length} 个群）`
                                  : "目标用户标识"
                              }
                              rules={[{ required: true, message: capScope === "group" ? "请选择或输入群标识" : "请输入用户标识" }]}
                            >
                              {capScope === "group" ? (
                                <AutoComplete
                                  options={groupOptions}
                                  filterOption={(input, option: any) =>
                                    String(option?.searchText || option?.value || "").includes(
                                      input.toLowerCase(),
                                    )
                                  }
                                  placeholder="下拉选择 Bot 已加入的群，或输入群号 / group_openid / 群 UUID"
                                />
                              ) : (
                                <Input placeholder="QQ 号 / OpenID / 用户 UUID" />
                              )}
                            </Form.Item>
                          </Col>
                          <Col xs={24} lg={4}>
                            <Form.Item label=" " className="dr-submit-item">
                              <Button
                                type="primary"
                                htmlType="submit"
                                block
                                loading={busyKey === "cap-grant"}
                              >
                                {capScope === "group" ? "授予全群" : "授予个人"}
                              </Button>
                            </Form.Item>
                          </Col>
                        </Row>
                      </Form>
                    </Space>
                  </Card>

                  <Card size="small" title={`按群授予的能力（${groupCapabilityRows.length}）`}>
                    <Table
                      size="small"
                      scroll={{ x: "max-content" }}
                      dataSource={groupCapabilityRows}
                      pagination={{ pageSize: 10 }}
                      locale={{ emptyText: "暂未配置群级能力授权" }}
                      columns={[
                        {
                          title: "能力",
                          dataIndex: "capability",
                          render: (v) => (
                            <Space direction="vertical" size={2}>
                              <Tag color="cyan">{v}</Tag>
                              {catalogById[v] ? (
                                <Text type="secondary" style={{ fontSize: 11 }}>
                                  {catalogById[v].label}
                                </Text>
                              ) : null}
                            </Space>
                          ),
                        },
                        {
                          title: "目标群聊",
                          render: (_, row) => {
                            const gName = resolveTargetGroupName(row.target);
                            return (
                              <div>
                                <Text strong>{gName || targetId(row.target) || "—"}</Text>
                                <div>
                                  <Text type="secondary" className="dr-mono" style={{ fontSize: 12 }}>
                                    {targetId(row.target)}
                                    {row.target?.subject_uuid
                                      ? ` · UUID ${shortUuid(row.target.subject_uuid)}`
                                      : ""}
                                  </Text>
                                </div>
                              </div>
                            );
                          },
                        },
                        {
                          title: "操作",
                          width: 100,
                          render: (_, row) => (
                            <Popconfirm
                              title={`撤销群 ${row.target?.name || targetId(row.target)} 的 ${row.capability} 能力？`}
                              onConfirm={() =>
                                writePermission(
                                  row.key,
                                  "capabilities/group/revoke",
                                  {
                                    capability: row.capability,
                                    group: targetId(row.target),
                                  },
                                  "已撤销该群能力授权",
                                )
                              }
                            >
                              <Button size="small" danger loading={busyKey === row.key}>
                                撤销
                              </Button>
                            </Popconfirm>
                          ),
                        },
                      ]}
                    />
                  </Card>

                  <Card size="small" title={`按个人授予的能力（${capabilityRows.length}）`}>
                    <Table
                      size="small"
                      scroll={{ x: "max-content" }}
                      dataSource={capabilityRows}
                      pagination={{ pageSize: 15 }}
                      locale={{ emptyText: "当前没有已授权的个人能力目标" }}
                      columns={[
                        {
                          title: "能力",
                          dataIndex: "capability",
                          render: (v) => (
                            <Space direction="vertical" size={2}>
                              <Tag color="blue">{v}</Tag>
                              {catalogById[v] ? (
                                <Text type="secondary" style={{ fontSize: 11 }}>
                                  {catalogById[v].label}
                                </Text>
                              ) : null}
                            </Space>
                          ),
                        },
                        {
                          title: "授权目标",
                          render: (_, row) => {
                            const nick = resolveTargetUserName(row.target);
                            const idText = targetId(row.target) || "—";
                            return nick ? (
                              <div>
                                <Text strong>{nick}</Text>
                                <div>
                                  <Text type="secondary" className="dr-mono" style={{ fontSize: 12 }}>
                                    {idText}
                                  </Text>
                                </div>
                              </div>
                            ) : (
                              <Text strong className="dr-mono">
                                {idText}
                              </Text>
                            );
                          },
                        },
                        {
                          title: "身份信息",
                          render: (_, row) => (
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {targetDetails(row.target)}
                            </Text>
                          ),
                        },
                        {
                          title: "操作",
                          width: 100,
                          render: (_, row) => (
                            <Popconfirm
                              title={`撤销 ${targetId(row.target)} 的 ${row.capability} 能力？`}
                              onConfirm={() =>
                                writePermission(
                                  row.key,
                                  "capabilities/revoke",
                                  {
                                    capability: row.capability,
                                    target: targetId(row.target),
                                  },
                                  "已撤销能力授权",
                                )
                              }
                            >
                              <Button
                                size="small"
                                danger
                                loading={busyKey === row.key}
                              >
                                撤销
                              </Button>
                            </Popconfirm>
                          ),
                        },
                      ]}
                    />
                  </Card>
                </Space>
              </Spin>
            ),
          },
          {
            key: "plugins",
            label: "插件开关",
            children: (
              <Spin spinning={loading && !overview}>
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Row gutter={[16, 16]}>
                    <Col xs={24} lg={12}>
                      <Card size="small" title="按群禁用 / 恢复">
                        <Form
                          form={groupPluginForm}
                          layout="vertical"
                          initialValues={{ blocked: true }}
                          onFinish={(v) =>
                            writePermission(
                              "plugin-group",
                              "plugins/group",
                              {
                                plugin: v.plugin.trim(),
                                group: v.group.trim(),
                                blocked: v.blocked,
                              },
                              v.blocked ? "已在目标群禁用插件" : "已恢复目标群插件",
                              () => groupPluginForm.resetFields(["group"]),
                            )
                          }
                        >
                          <Form.Item
                            label="插件标识"
                            name="plugin"
                            rules={[{ required: true, message: "请选择或输入插件" }]}
                          >
                            <AutoComplete
                              options={pluginOptions}
                              filterOption={(input, option) =>
                                String(option?.value || "")
                                  .toLowerCase()
                                  .includes(input.toLowerCase())
                              }
                              placeholder="plugin_id"
                            />
                          </Form.Item>
                          <Form.Item
                            label="群标识（支持下拉选择已加入的群）"
                            name="group"
                            rules={[{ required: true, message: "请选择或输入群标识" }]}
                          >
                            <AutoComplete
                              options={groupOptions}
                              filterOption={(input, option: any) =>
                                String(option?.searchText || option?.value || "").includes(
                                  input.toLowerCase(),
                                )
                              }
                              placeholder="下拉选择群聊，或输入群号 / group_openid / 群 UUID"
                            />
                          </Form.Item>
                          <Form.Item label="操作" name="blocked">
                            <Select
                              options={[
                                { value: true, label: "禁用" },
                                { value: false, label: "恢复" },
                              ]}
                            />
                          </Form.Item>
                          <Button
                            type="primary"
                            htmlType="submit"
                            loading={busyKey === "plugin-group"}
                          >
                            提交群规则
                          </Button>
                        </Form>
                      </Card>
                    </Col>
                    <Col xs={24} lg={12}>
                      <Card size="small" title="按用户禁用 / 恢复">
                        <Form
                          form={userPluginForm}
                          layout="vertical"
                          initialValues={{ blocked: true }}
                          onFinish={(v) =>
                            writePermission(
                              "plugin-user",
                              "plugins/user",
                              {
                                plugin: v.plugin.trim(),
                                target: v.target.trim(),
                                blocked: v.blocked,
                              },
                              v.blocked ? "已对用户禁用插件" : "已对用户恢复插件",
                              () => userPluginForm.resetFields(["target"]),
                            )
                          }
                        >
                          <Form.Item
                            label="插件标识"
                            name="plugin"
                            rules={[{ required: true, message: "请选择或输入插件" }]}
                          >
                            <AutoComplete
                              options={pluginOptions}
                              filterOption={(input, option) =>
                                String(option?.value || "")
                                  .toLowerCase()
                                  .includes(input.toLowerCase())
                              }
                              placeholder="plugin_id"
                            />
                          </Form.Item>
                          <Form.Item
                            label="用户标识"
                            name="target"
                            rules={[{ required: true, message: "请输入用户标识" }]}
                          >
                            <Input placeholder="QQ 号 / OpenID / 用户 UUID" />
                          </Form.Item>
                          <Form.Item label="操作" name="blocked">
                            <Select
                              options={[
                                { value: true, label: "禁用" },
                                { value: false, label: "恢复" },
                              ]}
                            />
                          </Form.Item>
                          <Button
                            type="primary"
                            htmlType="submit"
                            loading={busyKey === "plugin-user"}
                          >
                            提交用户规则
                          </Button>
                        </Form>
                      </Card>
                    </Col>
                  </Row>

                  <Table
                    size="small"
                    rowKey="id"
                    pagination={false}
                    scroll={{ x: "max-content" }}
                    dataSource={overview?.plugins || []}
                    columns={[
                      {
                        title: "插件",
                        dataIndex: "id",
                        width: 200,
                        render: (id) => <Text strong>{id}</Text>,
                      },
                      {
                        title: "禁用群组",
                        render: (_, plugin: any) =>
                          plugin.blocked_groups?.length ? (
                            <Space wrap>
                              {plugin.blocked_groups.map((g: string) => (
                                <Tag
                                  key={g}
                                  color="orange"
                                  closable
                                  onClose={(e) => {
                                    e.preventDefault();
                                    writePermission(
                                      `unblock-g-${plugin.id}-${g}`,
                                      "plugins/group",
                                      { plugin: plugin.id, group: g, blocked: false },
                                      "已恢复该群的插件权限",
                                    );
                                  }}
                                >
                                  {groupNameById[g] ? `${groupNameById[g]} (${g})` : g}
                                </Tag>
                              ))}
                            </Space>
                          ) : (
                            <Text type="secondary">—</Text>
                          ),
                      },
                      {
                        title: "禁用用户",
                        render: (_, plugin: any) =>
                          plugin.blocked_users?.length ? (
                            <Space wrap>
                              {plugin.blocked_users.map((u: string) => (
                                <Tag
                                  key={u}
                                  color="red"
                                  closable
                                  onClose={(e) => {
                                    e.preventDefault();
                                    writePermission(
                                      `unblock-u-${plugin.id}-${u}`,
                                      "plugins/user",
                                      { plugin: plugin.id, target: u, blocked: false },
                                      "已恢复该用户的插件权限",
                                    );
                                  }}
                                >
                                  {directory.userName(u) ? `${directory.userName(u)} (${u})` : u}
                                </Tag>
                              ))}
                            </Space>
                          ) : (
                            <Text type="secondary">—</Text>
                          ),
                      },
                    ]}
                  />
                </Space>
              </Spin>
            ),
          },
          {
            key: "global",
            label: "全局黑白名单",
            children: (
              <Spin spinning={loading && !overview}>
                <Row gutter={[16, 16]}>
                  {(
                    [
                      ["blacklist", "全局黑名单", blackForm, "red"],
                      ["whitelist", "全局白名单", whiteForm, "green"],
                    ] as const
                  ).map(([rule, title, form, color]) => (
                    <Col xs={24} lg={12} key={rule}>
                      <Card
                        size="small"
                        title={
                          <Space>
                            <StopOutlined />
                            <span>{title}</span>
                          </Space>
                        }
                      >
                        <Space direction="vertical" size={14} style={{ width: "100%" }}>
                          <Form
                            form={form}
                            layout="inline"
                            onFinish={(v) =>
                              writePermission(
                                `add-${rule}`,
                                `global/${rule}`,
                                { target: v.target.trim(), enabled: true },
                                `已加入${title}`,
                                () => form.resetFields(),
                              )
                            }
                          >
                            <Form.Item
                              name="target"
                              style={{ flex: 1 }}
                              rules={[{ required: true, message: "请输入目标标识" }]}
                            >
                              <Input placeholder="QQ 号 / OpenID / 用户 UUID" />
                            </Form.Item>
                            <Form.Item>
                              <Button
                                type="primary"
                                htmlType="submit"
                                loading={busyKey === `add-${rule}`}
                              >
                                加入
                              </Button>
                            </Form.Item>
                          </Form>

                          {(overview?.global?.[rule] || []).length ? (
                            <Table
                              size="small"
                              pagination={false}
                              scroll={{ x: "max-content" }}
                              rowKey={(t) => targetId(t)}
                              dataSource={overview?.global?.[rule] || []}
                              columns={[
                                {
                                  title: "目标",
                                  render: (_, t) => {
                                    const nick = resolveTargetUserName(t);
                                    const idText = targetId(t) || "—";
                                    return (
                                      <div>
                                        <Space size={6} wrap>
                                          {nick ? <Text strong>{nick}</Text> : null}
                                          <Tag color={color} style={{ marginInlineEnd: 0 }}>
                                            {idText}
                                          </Tag>
                                        </Space>
                                        <div>
                                          <Text type="secondary" style={{ fontSize: 12 }}>
                                            {targetDetails(t)}
                                          </Text>
                                        </div>
                                      </div>
                                    );
                                  },
                                },
                                {
                                  title: "操作",
                                  width: 80,
                                  render: (_, t) => (
                                    <Button
                                      size="small"
                                      onClick={() =>
                                        writePermission(
                                          `del-${rule}-${targetId(t)}`,
                                          `global/${rule}`,
                                          { target: targetId(t), enabled: false },
                                          `已从${title}移除`,
                                        )
                                      }
                                    >
                                      移除
                                    </Button>
                                  ),
                                },
                              ]}
                            />
                          ) : (
                            <Empty
                              image={Empty.PRESENTED_IMAGE_SIMPLE}
                              description={`${title}为空`}
                            />
                          )}
                        </Space>
                      </Card>
                    </Col>
                  ))}
                </Row>
              </Spin>
            ),
          },
          {
            key: "users",
            label: (
              <Space size={4}>
                <UserOutlined />
                <span>Web 账号管理</span>
              </Space>
            ),
            children: (
              <Table
                size="small"
                loading={loading}
                rowKey="id"
                scroll={{ x: "max-content" }}
                dataSource={users}
                pagination={{ pageSize: 15 }}
                columns={[
                  {
                    title: "用户名",
                    key: "username",
                    render: (_, u) => (
                      <Space>
                        <Text strong>{u.username}</Text>
                        {u.id === profile.user?.id ? <Tag color="blue">当前</Tag> : null}
                      </Space>
                    ),
                  },
                  {
                    title: "显示名",
                    dataIndex: "display_name",
                    render: (v) => v || "—",
                  },
                  {
                    title: "绑定 QQ / OpenID",
                    key: "binding",
                    render: (_, u) => {
                      if (!u.binding && !u.subject_uuid) return <Text type="secondary">未绑定</Text>;
                      const label =
                        u.external_label ||
                        u.binding?.external_label ||
                        (u.legacy_qq ? `QQ ${u.legacy_qq}` : "已绑定");
                      const details: string[] = [];
                      const adapter = u.primary_adapter || u.binding?.primary_adapter;
                      if (adapter) details.push(`适配器 ${adapter}`);
                      if (u.subject_uuid) details.push(`UUID ${shortUuid(u.subject_uuid)}`);
                      if (u.legacy_qq) details.push(`QQ ${u.legacy_qq}`);
                      return (
                        <div>
                          <Text strong>{label}</Text>
                          <div>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {details.join(" · ") || "—"}
                            </Text>
                          </div>
                        </div>
                      );
                    },
                  },
                  {
                    title: "状态",
                    dataIndex: "is_disabled",
                    render: (disabled) =>
                      disabled ? <Tag color="error">已禁用</Tag> : <Tag color="success">正常</Tag>,
                  },
                  {
                    title: "活跃会话",
                    dataIndex: "active_sessions",
                    render: (v) => v ?? 0,
                  },
                  {
                    title: "最近登录",
                    dataIndex: "last_login_at",
                    render: (v) => formatDateTime(v),
                  },
                  {
                    title: "操作",
                    key: "actions",
                    render: (_, u) => {
                      const isSelf = u.id === profile.user?.id;
                      const encoded = encodeURIComponent(u.id);
                      return (
                        <Space size={4} wrap>
                          <Popconfirm
                            title={
                              u.is_disabled
                                ? `启用账号 ${u.username}？`
                                : `禁用账号 ${u.username}？该账号全部会话会立即失效。`
                            }
                            onConfirm={() =>
                              writeAdmin(
                                `disable-${u.id}`,
                                `users/${encoded}/disable`,
                                { disabled: !u.is_disabled },
                                u.is_disabled ? "账号已启用" : "账号已禁用",
                              )
                            }
                            disabled={isSelf && !u.is_disabled}
                          >
                            <Button
                              size="small"
                              disabled={isSelf && !u.is_disabled}
                              loading={busyKey === `disable-${u.id}`}
                            >
                              {u.is_disabled ? "启用" : "禁用"}
                            </Button>
                          </Popconfirm>
                          <Popconfirm
                            title={`强制下线账号 ${u.username}？`}
                            onConfirm={() =>
                              writeAdmin(
                                `logout-${u.id}`,
                                `users/${encoded}/force-logout`,
                                {},
                                "已强制下线该账号全部会话",
                                isSelf,
                              )
                            }
                          >
                            <Button size="small" loading={busyKey === `logout-${u.id}`}>
                              强制下线
                            </Button>
                          </Popconfirm>
                          {u.binding || u.subject_uuid ? (
                            <Popconfirm
                              title={`解除账号 ${u.username} 的 QQ / OpenID 绑定？`}
                              onConfirm={() =>
                                writeAdmin(
                                  `unbind-${u.id}`,
                                  `users/${encoded}/unbind`,
                                  {},
                                  "已解除该账号的身份绑定",
                                  isSelf,
                                )
                              }
                            >
                              <Button size="small" danger loading={busyKey === `unbind-${u.id}`}>
                                解绑
                              </Button>
                            </Popconfirm>
                          ) : null}
                        </Space>
                      );
                    },
                  },
                ]}
              />
            ),
          },
        ]}
      />
    </Card>
  );
};
