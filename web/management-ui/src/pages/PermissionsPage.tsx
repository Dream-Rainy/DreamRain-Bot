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
  UserOutlined,
} from "@ant-design/icons";
import { apiRequest, formatDateTime, shortUuid } from "../api/client";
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
  const [activeTab, setActiveTab] = useState("capabilities");
  const [overview, setOverview] = useState<any>(null);
  const [users, setUsers] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string>("");

  const [capForm] = Form.useForm();
  const [groupPluginForm] = Form.useForm();
  const [userPluginForm] = Form.useForm();
  const [blackForm] = Form.useForm();
  const [whiteForm] = Form.useForm();

  const loadOverview = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<any>("permissions/overview");
      setOverview(data);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setLoading(false);
    }
  }, [message]);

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

  const capOptions = Array.from(
    new Set([
      ...(overview?.known_capabilities || []),
      ...(overview?.capabilities || []).map((c: any) => c.capability),
    ]),
  )
    .filter(Boolean)
    .map((value: string) => ({ value }));

  const pluginOptions = (overview?.plugins || []).map((p: any) => ({ value: p.id }));

  const capabilityRows: any[] = [];
  for (const entry of overview?.capabilities || []) {
    for (const target of entry.targets || []) {
      capabilityRows.push({
        key: `${entry.capability}:${targetId(target)}`,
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
        <Button
          icon={<ReloadOutlined />}
          loading={loading}
          onClick={() => (activeTab === "users" ? loadUsers() : loadOverview())}
        >
          刷新数据
        </Button>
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
                  <Card size="small" title="授予全局能力">
                    <Form
                      form={capForm}
                      layout="inline"
                      style={{ rowGap: 12 }}
                      onFinish={(values) =>
                        writePermission(
                          "cap-grant",
                          "capabilities/grant",
                          {
                            capability: values.capability.trim(),
                            target: values.target.trim(),
                          },
                          "能力已授予",
                          () => capForm.resetFields(),
                        )
                      }
                    >
                      <Form.Item
                        name="capability"
                        label="能力名"
                        rules={[{ required: true, message: "请输入能力名" }]}
                      >
                        <AutoComplete
                          style={{ width: 220 }}
                          options={capOptions}
                          placeholder="例如 tournament.admin"
                        />
                      </Form.Item>
                      <Form.Item
                        name="target"
                        label="目标标识"
                        rules={[{ required: true, message: "请输入目标" }]}
                      >
                        <Input
                          style={{ width: 280 }}
                          placeholder="QQ 号 / OpenID / 用户 UUID"
                        />
                      </Form.Item>
                      <Form.Item>
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={busyKey === "cap-grant"}
                        >
                          授予能力
                        </Button>
                      </Form.Item>
                    </Form>
                  </Card>

                  <Table
                    size="small"
                    dataSource={capabilityRows}
                    pagination={{ pageSize: 15 }}
                    locale={{ emptyText: "当前没有已授权的能力目标" }}
                    columns={[
                      {
                        title: "能力",
                        dataIndex: "capability",
                        render: (v) => <Tag color="blue">{v}</Tag>,
                      },
                      {
                        title: "授权目标",
                        render: (_, row) => (
                          <Text strong className="dr-mono">
                            {targetId(row.target) || "—"}
                          </Text>
                        ),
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
                            <AutoComplete options={pluginOptions} placeholder="plugin_id" />
                          </Form.Item>
                          <Form.Item
                            label="群标识"
                            name="group"
                            rules={[{ required: true, message: "请输入群标识" }]}
                          >
                            <Input placeholder="群号 / group_openid / 群 UUID" />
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
                            <AutoComplete options={pluginOptions} placeholder="plugin_id" />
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
                                  {g}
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
                                  {u}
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
                              rowKey={(t) => targetId(t)}
                              dataSource={overview?.global?.[rule] || []}
                              columns={[
                                {
                                  title: "目标",
                                  render: (_, t) => (
                                    <div>
                                      <Tag color={color}>{targetId(t) || "—"}</Tag>
                                      <div>
                                        <Text type="secondary" style={{ fontSize: 12 }}>
                                          {targetDetails(t)}
                                        </Text>
                                      </div>
                                    </div>
                                  ),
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
