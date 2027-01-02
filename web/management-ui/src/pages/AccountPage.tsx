import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Col,
  Descriptions,
  Form,
  Input,
  Popconfirm,
  Row,
  Space,
  Steps,
  Tag,
  Typography,
} from "antd";
import {
  CheckCircleOutlined,
  CopyOutlined,
  DisconnectOutlined,
  LinkOutlined,
  LockOutlined,
  SafetyCertificateOutlined,
} from "@ant-design/icons";
import { apiRequest, copyText, formatDateTime, shortUuid } from "../api/client";
import { MODULE_META, type BindStatusResponse, type ModuleId, type Profile } from "../types";

const { Text } = Typography;

interface AccountPageProps {
  profile: Profile;
  onProfileChange: (next: Profile) => void;
  onReloadProfile: (force?: boolean) => Promise<void>;
}

interface ActiveBind {
  code: string;
  status: "pending" | "bot_verified";
  expiresAt: number;
  candidate: BindStatusResponse["candidate"];
}

export const AccountPage: React.FC<AccountPageProps> = ({
  profile,
  onProfileChange,
  onReloadProfile,
}) => {
  const { message } = AntdApp.useApp();
  const [bindState, setBindState] = useState<ActiveBind | null>(null);
  const [secondsLeft, setSecondsLeft] = useState(0);
  const [bindLoading, setBindLoading] = useState(false);
  const [confirmLoading, setConfirmLoading] = useState(false);
  const [rejectLoading, setRejectLoading] = useState(false);
  const [unbindLoading, setUnbindLoading] = useState(false);
  const [passwordLoading, setPasswordLoading] = useState(false);
  const [passwordForm] = Form.useForm();
  const pollBusyRef = useRef(false);

  useEffect(() => {
    let alive = true;
    apiRequest<BindStatusResponse>("account/bind/status")
      .then((data) => {
        if (!alive) return;
        if (
          data.code &&
          (data.status === "pending" || data.status === "bot_verified")
        ) {
          setBindState({
            code: data.code,
            status: data.status,
            expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
            candidate: data.candidate || null,
          });
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (!bindState) return;
    const tick = () => {
      const left = Math.max(0, Math.ceil((bindState.expiresAt - Date.now()) / 1000));
      setSecondsLeft(left);
      if (left === 0) {
        setBindState(null);
        message.warning("绑定码已过期，请重新生成。");
      }
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [bindState?.code, bindState?.expiresAt]);

  useEffect(() => {
    if (!bindState || bindState.status !== "pending") return;
    const code = bindState.code;
    const timer = window.setInterval(async () => {
      if (pollBusyRef.current) return;
      pollBusyRef.current = true;
      try {
        const data = await apiRequest<BindStatusResponse>("account/bind/status");
        if (!data.code || !["pending", "bot_verified"].includes(String(data.status))) {
          setBindState(null);
          return;
        }
        setBindState({
          code: data.code,
          status: data.status as "pending" | "bot_verified",
          expiresAt:
            typeof data.expires_in === "number"
              ? Date.now() + data.expires_in * 1000
              : bindState.expiresAt,
          candidate: data.candidate || null,
        });
      } catch {
        // Retry silently while polling.
      } finally {
        pollBusyRef.current = false;
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [bindState?.code, bindState?.status]);

  const handleStartBind = async () => {
    setBindLoading(true);
    try {
      const data = await apiRequest<BindStatusResponse>("account/bind/start", {});
      if (!data.code) throw new Error("未能生成绑定码");
      setBindState({
        code: data.code,
        status: "pending",
        expiresAt: Date.now() + Number(data.expires_in || 600) * 1000,
        candidate: null,
      });
      message.success("绑定码已生成，请在机器人会话中发送绑定指令");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setBindLoading(false);
    }
  };

  const handleConfirmBind = async () => {
    if (!bindState) return;
    setConfirmLoading(true);
    try {
      const next = await apiRequest<Profile>("account/bind/confirm", {
        code: bindState.code,
      });
      setBindState(null);
      onProfileChange(next);
      message.success("身份绑定成功，权限已更新");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setConfirmLoading(false);
    }
  };

  const handleRejectBind = async () => {
    if (!bindState) return;
    setRejectLoading(true);
    try {
      await apiRequest("account/bind/reject", { code: bindState.code });
      setBindState(null);
      message.info("已拒绝该身份绑定");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setRejectLoading(false);
    }
  };

  const handleUnbind = async () => {
    setUnbindLoading(true);
    try {
      await apiRequest("account/unbind", {});
      setBindState(null);
      await onReloadProfile(false);
      message.success("已解除身份绑定");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setUnbindLoading(false);
    }
  };

  const handlePasswordChange = async (values: {
    current_password: string;
    new_password: string;
  }) => {
    setPasswordLoading(true);
    try {
      await apiRequest("account/password", {
        current_password: values.current_password,
        new_password: values.new_password,
      });
      passwordForm.resetFields();
      message.success("密码已修改");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setPasswordLoading(false);
    }
  };

  const roles: string[] = [];
  if (profile.admin) roles.push("超级用户");
  for (const cap of profile.capabilities || []) {
    if (!roles.includes(cap)) roles.push(cap);
  }

  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={12}>
        <Card
          title={
            <Space>
              <SafetyCertificateOutlined />
              <span>账号与权限概览</span>
            </Space>
          }
        >
          <Descriptions column={1} size="small" bordered>
            <Descriptions.Item label="用户名">
              <Text strong>{profile.user?.username || "—"}</Text>
            </Descriptions.Item>
            <Descriptions.Item label="显示名">
              {profile.user?.display_name || "未设置"}
            </Descriptions.Item>
            <Descriptions.Item label="身份绑定状态">
              {profile.bound ? (
                <Tag color="success" icon={<CheckCircleOutlined />}>
                  已绑定
                </Tag>
              ) : (
                <Tag color="warning">未绑定</Tag>
              )}
            </Descriptions.Item>
            <Descriptions.Item label="角色与能力">
              <Space wrap size={[6, 6]}>
                {roles.length ? (
                  roles.map((r) => (
                    <Tag key={r} color={r === "超级用户" ? "blue" : "geekblue"}>
                      {r}
                    </Tag>
                  ))
                ) : (
                  <Text type="secondary">无额外角色或能力</Text>
                )}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label="已解锁模块">
              <Space wrap size={[6, 6]}>
                <Tag>账号中心</Tag>
                {(profile.modules || []).map((id) => (
                  <Tag key={id} color="cyan">
                    {MODULE_META[id as ModuleId]?.title || id}
                  </Tag>
                ))}
              </Space>
            </Descriptions.Item>
          </Descriptions>
        </Card>
      </Col>

      <Col xs={24} lg={12}>
        <Card
          title={
            <Space>
              <LinkOutlined />
              <span>QQ / OpenID 身份绑定</span>
            </Space>
          }
          extra={
            <Space>
              <Button
                type="primary"
                loading={bindLoading}
                onClick={handleStartBind}
              >
                {profile.bound ? "重新绑定" : "生成绑定码"}
              </Button>
              {profile.bound ? (
                <Popconfirm
                  title="确定解除当前身份绑定？"
                  description="解除后关联业务模块与权限将不可用。"
                  onConfirm={handleUnbind}
                >
                  <Button
                    danger
                    icon={<DisconnectOutlined />}
                    loading={unbindLoading}
                  >
                    解绑
                  </Button>
                </Popconfirm>
              ) : null}
            </Space>
          }
        >
          {profile.bound && profile.binding ? (
            <Descriptions column={1} size="small" bordered>
              <Descriptions.Item label="外部身份">
                {profile.binding.external_label ||
                  (profile.binding.legacy_qq
                    ? `QQ ${profile.binding.legacy_qq}`
                    : "已绑定")}
              </Descriptions.Item>
              <Descriptions.Item label="适配器">
                {profile.binding.primary_adapter || "—"}
              </Descriptions.Item>
              <Descriptions.Item label="QQ 号">
                {profile.binding.legacy_qq || "—"}
              </Descriptions.Item>
              <Descriptions.Item label="用户 UUID">
                <Text copyable={{ text: profile.binding.subject_uuid }}>
                  {shortUuid(profile.binding.subject_uuid)}
                </Text>
              </Descriptions.Item>
              <Descriptions.Item label="绑定时间">
                {formatDateTime(profile.binding.bound_at)}
              </Descriptions.Item>
            </Descriptions>
          ) : (
            <Alert
              type="warning"
              showIcon
              message="尚未绑定 QQ / OpenID 身份"
              description="点击右上角「生成绑定码」，在机器人会话中完成核验即可解锁公会战、别名审批、赛事管理等权限。"
            />
          )}

          {bindState ? (
            <Card
              size="small"
              style={{
                marginTop: 16,
                background: "var(--dr-surface-tint)",
                borderColor: "var(--dr-surface-tint-border)",
              }}
            >
              <Space direction="vertical" size={12} style={{ width: "100%" }}>
                <Steps
                  size="small"
                  current={bindState.status === "bot_verified" ? 2 : 1}
                  items={[
                    { title: "生成绑定码" },
                    { title: "机器人发送指令" },
                    { title: "确认身份" },
                  ]}
                />
                <div style={{ textAlign: "center" }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    绑定码剩余 {Math.floor(secondsLeft / 60)}:
                    {String(secondsLeft % 60).padStart(2, "0")}
                  </Text>
                  <div className="dr-code-pill">{bindState.code}</div>
                </div>
                <Space.Compact style={{ width: "100%" }}>
                  <Input
                    readOnly
                    className="dr-mono"
                    value={`/web bind ${bindState.code}`}
                  />
                  <Button
                    icon={<CopyOutlined />}
                    onClick={async () => {
                      try {
                        await copyText(`/web bind ${bindState.code}`);
                        message.success("已复制绑定指令");
                      } catch (err: any) {
                        message.error(err.message);
                      }
                    }}
                  >
                    复制指令
                  </Button>
                </Space.Compact>

                {bindState.status === "bot_verified" && bindState.candidate ? (
                  <Alert
                    type="success"
                    showIcon
                    message="机器人已核验候补身份，请确认是否为本人"
                    description={
                      <Space direction="vertical" size={10} style={{ width: "100%", marginTop: 8 }}>
                        <Descriptions size="small" column={{ xs: 1, sm: 2 }} bordered>
                          <Descriptions.Item label="适配器">
                            {bindState.candidate.adapter || "—"}
                          </Descriptions.Item>
                          <Descriptions.Item label="显示名">
                            {bindState.candidate.display_name || "—"}
                          </Descriptions.Item>
                          <Descriptions.Item label="外部标识">
                            {bindState.candidate.external_label || "—"}
                          </Descriptions.Item>
                          <Descriptions.Item label="QQ 号">
                            {bindState.candidate.legacy_qq || "—"}
                          </Descriptions.Item>
                        </Descriptions>
                        <Space wrap>
                          <Button
                            type="primary"
                            loading={confirmLoading}
                            onClick={handleConfirmBind}
                          >
                            确认绑定
                          </Button>
                          <Button
                            danger
                            loading={rejectLoading}
                            onClick={handleRejectBind}
                          >
                            不是本人，拒绝
                          </Button>
                        </Space>
                      </Space>
                    }
                  />
                ) : (
                  <Alert
                    type="info"
                    showIcon
                    message="等待机器人在 QQ / OpenID 会话中核验身份（自动轮询中…）"
                  />
                )}
              </Space>
            </Card>
          ) : null}
        </Card>
      </Col>

      <Col xs={24} lg={12}>
        <Card
          title={
            <Space>
              <LockOutlined />
              <span>修改登录密码</span>
            </Space>
          }
        >
          <Form
            form={passwordForm}
            layout="vertical"
            onFinish={handlePasswordChange}
            requiredMark={false}
          >
            <Form.Item
              label="当前密码"
              name="current_password"
              rules={[{ required: true, message: "请输入当前密码" }]}
            >
              <Input.Password autoComplete="current-password" />
            </Form.Item>
            <Form.Item
              label="新密码"
              name="new_password"
              rules={[
                { required: true, message: "请输入新密码" },
                { min: 8, max: 128, message: "密码长度需为 8-128 位" },
              ]}
            >
              <Input.Password autoComplete="new-password" placeholder="至少 8 位" />
            </Form.Item>
            <Form.Item
              label="确认新密码"
              name="confirm"
              dependencies={["new_password"]}
              rules={[
                { required: true, message: "请再次输入新密码" },
                ({ getFieldValue }) => ({
                  validator(_, value) {
                    if (!value || getFieldValue("new_password") === value) {
                      return Promise.resolve();
                    }
                    return Promise.reject(new Error("两次输入的新密码不一致"));
                  },
                }),
              ]}
            >
              <Input.Password autoComplete="new-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={passwordLoading}>
              保存新密码
            </Button>
          </Form>
        </Card>
      </Col>
    </Row>
  );
};
