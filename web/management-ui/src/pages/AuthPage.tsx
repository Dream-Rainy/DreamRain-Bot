import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Form,
  Input,
  Space,
  Steps,
  Tabs,
  Typography,
} from "antd";
import {
  CopyOutlined,
  KeyOutlined,
  LockOutlined,
  UserAddOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { apiRequest, copyText } from "../api/client";
import { ThemeModeControl } from "../theme";
import type { Profile } from "../types";

const { Title, Text, Paragraph } = Typography;

interface AuthPageProps {
  initialNotice?: { text: string; isError: boolean } | null;
  onAuthenticated: (profile: Profile) => void;
}

interface ResetState {
  code: string;
  username: string;
  expiresAt: number;
  status: string;
}

export const AuthPage: React.FC<AuthPageProps> = ({
  initialNotice,
  onAuthenticated,
}) => {
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState<string>("login");
  const [loginLoading, setLoginLoading] = useState(false);
  const [registerLoading, setRegisterLoading] = useState(false);
  const [resetLoading, setResetLoading] = useState(false);
  const [completeLoading, setCompleteLoading] = useState(false);
  const [formError, setFormError] = useState<string>("");
  const [resetState, setResetState] = useState<ResetState | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number>(0);

  const [loginForm] = Form.useForm();
  const [registerForm] = Form.useForm();
  const [resetStartForm] = Form.useForm();
  const [resetCompleteForm] = Form.useForm();
  const pollBusyRef = useRef(false);

  useEffect(() => {
    if (!resetState) return;
    const tick = () => {
      const left = Math.max(0, Math.ceil((resetState.expiresAt - Date.now()) / 1000));
      setSecondsLeft(left);
      if (left === 0 && resetState.status === "pending") {
        setResetState((prev) => (prev ? { ...prev, status: "expired" } : null));
      }
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [resetState?.code, resetState?.expiresAt, resetState?.status]);

  useEffect(() => {
    if (!resetState || resetState.status !== "pending") return;
    const code = resetState.code;
    const poll = window.setInterval(async () => {
      if (pollBusyRef.current) return;
      pollBusyRef.current = true;
      try {
        const data = await apiRequest<{ status: string; expires_in?: number }>(
          "auth/reset/status?code=" + encodeURIComponent(code),
          undefined,
          { silentAuth: true },
        );
        setResetState((prev) => {
          if (!prev || prev.code !== code) return prev;
          return {
            ...prev,
            status: data.status,
            expiresAt:
              typeof data.expires_in === "number"
                ? Date.now() + data.expires_in * 1000
                : prev.expiresAt,
          };
        });
      } catch (err: any) {
        if (err?.status === 404) {
          setResetState((prev) =>
            prev && prev.code === code ? { ...prev, status: "expired" } : prev,
          );
        }
      } finally {
        pollBusyRef.current = false;
      }
    }, 2500);
    return () => window.clearInterval(poll);
  }, [resetState?.code, resetState?.status]);

  const handleLogin = async (values: { username: string; password: string }) => {
    setFormError("");
    setLoginLoading(true);
    try {
      const profile = await apiRequest<Profile>(
        "auth/login",
        {
          username: values.username.trim(),
          password: values.password,
        },
        { silentAuth: true },
      );
      message.success("登录成功");
      onAuthenticated(profile);
    } catch (err: any) {
      setFormError(err.message || "登录失败");
    } finally {
      setLoginLoading(false);
    }
  };

  const handleRegister = async (values: {
    username: string;
    display_name?: string;
    password: string;
  }) => {
    setFormError("");
    setRegisterLoading(true);
    try {
      const profile = await apiRequest<Profile>(
        "auth/register",
        {
          username: values.username.trim(),
          display_name: values.display_name?.trim() || undefined,
          password: values.password,
        },
        { silentAuth: true },
      );
      message.success("账号已创建，请前往账号中心绑定 QQ / OpenID");
      onAuthenticated(profile);
    } catch (err: any) {
      setFormError(err.message || "注册失败");
    } finally {
      setRegisterLoading(false);
    }
  };

  const handleResetStart = async (values: { username: string }) => {
    setFormError("");
    setResetLoading(true);
    try {
      const data = await apiRequest<{ code: string; expires_in?: number }>(
        "auth/reset/start",
        { username: values.username.trim() },
        { silentAuth: true },
      );
      setResetState({
        code: data.code,
        username: values.username.trim(),
        expiresAt: Date.now() + Number(data.expires_in || 600) * 1000,
        status: "pending",
      });
      resetCompleteForm.resetFields();
      message.success("重置码已生成，请在机器人会话中发送核验指令");
    } catch (err: any) {
      setFormError(err.message || "获取重置码失败");
    } finally {
      setResetLoading(false);
    }
  };

  const handleResetComplete = async (values: { new_password: string }) => {
    if (!resetState) return;
    setFormError("");
    setCompleteLoading(true);
    try {
      await apiRequest(
        "auth/reset/complete",
        {
          code: resetState.code,
          new_password: values.new_password,
        },
        { silentAuth: true },
      );
      message.success("密码已重置，请使用新密码登录");
      loginForm.setFieldValue("username", resetState.username);
      setResetState(null);
      setActiveTab("login");
    } catch (err: any) {
      setFormError(err.message || "密码重置失败");
    } finally {
      setCompleteLoading(false);
    }
  };

  const resetStep = !resetState
    ? 0
    : resetState.status === "bot_verified"
      ? 2
      : 1;

  return (
    <div className="dr-auth-shell">
      <div className="dr-auth-theme-toggle">
        <ThemeModeControl />
      </div>
      <Card className="dr-auth-card" bordered={false}>
        <Space direction="vertical" size={4} style={{ width: "100%", marginBottom: 20 }}>
          <Space align="center" size={12}>
            <div className="dr-brand-mark">DR</div>
            <div>
              <Title level={4} style={{ margin: 0 }}>
                DreamRain 管理工作台
              </Title>
              <Text type="secondary" style={{ fontSize: 12 }}>
                独立账号认证 · QQ / OpenID 身份由机器人核验
              </Text>
            </div>
          </Space>
        </Space>

        {initialNotice?.text ? (
          <Alert
            type={initialNotice.isError ? "error" : "info"}
            message={initialNotice.text}
            showIcon
            style={{ marginBottom: 16 }}
          />
        ) : null}

        {formError ? (
          <Alert
            type="error"
            message={formError}
            showIcon
            closable
            onClose={() => setFormError("")}
            style={{ marginBottom: 16 }}
          />
        ) : null}

        <Tabs
          activeKey={activeTab}
          onChange={(key) => {
            setActiveTab(key);
            setFormError("");
          }}
          items={[
            {
              key: "login",
              label: "登录",
              children: (
                <Form
                  form={loginForm}
                  layout="vertical"
                  onFinish={handleLogin}
                  requiredMark={false}
                >
                  <Form.Item
                    label="用户名"
                    name="username"
                    rules={[
                      { required: true, message: "请输入用户名" },
                      { min: 3, max: 32, message: "用户名长度为 3-32 位" },
                    ]}
                  >
                    <Input
                      prefix={<UserOutlined />}
                      placeholder="请输入管理账号用户名"
                      autoComplete="username"
                      size="large"
                    />
                  </Form.Item>
                  <Form.Item
                    label="密码"
                    name="password"
                    rules={[
                      { required: true, message: "请输入密码" },
                      { min: 8, max: 128, message: "密码长度至少 8 位" },
                    ]}
                  >
                    <Input.Password
                      prefix={<LockOutlined />}
                      placeholder="请输入密码"
                      autoComplete="current-password"
                      size="large"
                    />
                  </Form.Item>
                  <Button
                    type="primary"
                    htmlType="submit"
                    loading={loginLoading}
                    block
                    size="large"
                  >
                    登录
                  </Button>
                </Form>
              ),
            },
            {
              key: "register",
              label: "注册",
              children: (
                <Form
                  form={registerForm}
                  layout="vertical"
                  onFinish={handleRegister}
                  requiredMark={false}
                >
                  <Paragraph type="secondary" style={{ fontSize: 13 }}>
                    注册后自动登录，进入「账号中心」绑定 QQ / OpenID 后即可解锁对应模块权限。
                  </Paragraph>
                  <Form.Item
                    label="用户名"
                    name="username"
                    rules={[
                      { required: true, message: "请输入用户名" },
                      {
                        pattern: /^[A-Za-z][A-Za-z0-9_.-]{2,31}$/,
                        message: "3-32 位，以字母开头，仅含字母、数字、_ . -",
                      },
                    ]}
                  >
                    <Input
                      prefix={<UserAddOutlined />}
                      placeholder="例如 alice_01"
                      autoComplete="username"
                    />
                  </Form.Item>
                  <Form.Item label="显示名（选填）" name="display_name">
                    <Input maxLength={64} placeholder="用于界面展示的昵称" />
                  </Form.Item>
                  <Form.Item
                    label="密码"
                    name="password"
                    rules={[
                      { required: true, message: "请设置密码" },
                      { min: 8, max: 128, message: "密码长度需为 8-128 位" },
                    ]}
                  >
                    <Input.Password
                      prefix={<LockOutlined />}
                      autoComplete="new-password"
                      placeholder="至少 8 位"
                    />
                  </Form.Item>
                  <Form.Item
                    label="确认密码"
                    name="confirm"
                    dependencies={["password"]}
                    rules={[
                      { required: true, message: "请再次输入密码" },
                      ({ getFieldValue }) => ({
                        validator(_, value) {
                          if (!value || getFieldValue("password") === value) {
                            return Promise.resolve();
                          }
                          return Promise.reject(new Error("两次输入的密码不一致"));
                        },
                      }),
                    ]}
                  >
                    <Input.Password
                      prefix={<LockOutlined />}
                      autoComplete="new-password"
                      placeholder="再次输入密码"
                    />
                  </Form.Item>
                  <Button
                    type="primary"
                    htmlType="submit"
                    loading={registerLoading}
                    block
                    size="large"
                  >
                    注册并登录
                  </Button>
                </Form>
              ),
            },
            {
              key: "reset",
              label: "找回密码",
              children: (
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Steps
                    size="small"
                    current={resetStep}
                    items={[
                      { title: "获取重置码" },
                      { title: "机器人核验" },
                      { title: "设置新密码" },
                    ]}
                  />
                  <Form
                    form={resetStartForm}
                    layout="vertical"
                    onFinish={handleResetStart}
                    requiredMark={false}
                  >
                    <Form.Item
                      label="用户名"
                      name="username"
                      rules={[{ required: true, message: "请输入已绑定身份的用户名" }]}
                    >
                      <Input
                        prefix={<KeyOutlined />}
                        placeholder="仅已绑定 QQ / OpenID 的账号可自助重置"
                      />
                    </Form.Item>
                    <Button
                      type="primary"
                      htmlType="submit"
                      loading={resetLoading}
                      block
                    >
                      {resetState ? "重新获取重置码" : "获取重置码"}
                    </Button>
                  </Form>

                  {resetState ? (
                    <Card
                      size="small"
                      style={{
                        background: "var(--dr-surface-tint)",
                        borderColor: "var(--dr-surface-tint-border)",
                      }}
                    >
                      <Space
                        direction="vertical"
                        size={10}
                        style={{ width: "100%" }}
                      >
                        <div style={{ textAlign: "center" }}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            重置码（剩余 {Math.floor(secondsLeft / 60)}:
                            {String(secondsLeft % 60).padStart(2, "0")}）
                          </Text>
                          <div className="dr-code-pill">{resetState.code}</div>
                        </div>
                        <Space.Compact style={{ width: "100%" }}>
                          <Input
                            readOnly
                            className="dr-mono"
                            value={`/web reset ${resetState.code}`}
                          />
                          <Button
                            icon={<CopyOutlined />}
                            onClick={async () => {
                              try {
                                await copyText(`/web reset ${resetState.code}`);
                                message.success("已复制重置指令");
                              } catch (err: any) {
                                message.error(err.message);
                              }
                            }}
                          >
                            复制
                          </Button>
                        </Space.Compact>
                        <Alert
                          showIcon
                          type={
                            resetState.status === "bot_verified"
                              ? "success"
                              : resetState.status === "pending"
                                ? "info"
                                : "warning"
                          }
                          message={
                            resetState.status === "bot_verified"
                              ? "机器人已核验通过，请立即设置新密码。"
                              : resetState.status === "pending"
                                ? "请在已绑定的 QQ / OpenID 会话中发送上方指令，页面将自动检测状态…"
                                : "重置码已失效，请重新获取。"
                          }
                        />
                        {resetState.status === "bot_verified" ? (
                          <Form
                            form={resetCompleteForm}
                            layout="vertical"
                            onFinish={handleResetComplete}
                            requiredMark={false}
                          >
                            <Form.Item
                              label="新密码"
                              name="new_password"
                              rules={[
                                { required: true, message: "请输入新密码" },
                                { min: 8, max: 128, message: "密码长度需为 8-128 位" },
                              ]}
                            >
                              <Input.Password placeholder="至少 8 位新密码" />
                            </Form.Item>
                            <Form.Item
                              label="确认新密码"
                              name="confirm"
                              dependencies={["new_password"]}
                              rules={[
                                { required: true, message: "请确认新密码" },
                                ({ getFieldValue }) => ({
                                  validator(_, value) {
                                    if (
                                      !value ||
                                      getFieldValue("new_password") === value
                                    ) {
                                      return Promise.resolve();
                                    }
                                    return Promise.reject(
                                      new Error("两次输入的密码不一致"),
                                    );
                                  },
                                }),
                              ]}
                            >
                              <Input.Password placeholder="再次输入新密码" />
                            </Form.Item>
                            <Button
                              type="primary"
                              htmlType="submit"
                              loading={completeLoading}
                              block
                            >
                              确认重置密码
                            </Button>
                          </Form>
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
    </div>
  );
};
