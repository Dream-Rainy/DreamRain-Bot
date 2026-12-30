import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Badge,
  Button,
  Card,
  Col,
  Collapse,
  Descriptions,
  Divider,
  Empty,
  Form,
  Input,
  List,
  Popconfirm,
  Row,
  Select,
  Space,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  CheckCircleOutlined,
  CopyOutlined,
  DisconnectOutlined,
  KeyOutlined,
  LinkOutlined,
  MailOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  StopOutlined,
  TeamOutlined,
} from "@ant-design/icons";
import { apiRequest, copyText, shortUuid } from "../api/client";
import { isPlaceholderGroupName, useDirectory } from "../api/directory";
import type { Profile } from "../types";

const { Text, Paragraph } = Typography;

interface SelfServicePageProps {
  profile: Profile;
  onReloadProfile: (force?: boolean) => Promise<void>;
}

interface LxnsAccountItem {
  account_key: string;
  account_name: string;
  is_default: boolean;
  maimai_friend_code: string;
  maimai_name: string;
  chunithm_friend_code: string;
  chunithm_name: string;
}

interface LxnsOAuthStatus {
  status: "none" | "pending" | "bound" | "error" | string;
  message: string;
  account_key: string;
  state: string;
  bind_uri: string;
  expires_in: number;
}

interface LxnsOverviewResponse {
  accounts: LxnsAccountItem[];
  needs_default_choice: boolean;
  oauth_available: boolean;
  oauth: LxnsOAuthStatus;
}

interface PriconneAccountItem {
  ref: string;
  uid: string;
  name: string;
  preferred: boolean;
}

interface PriconneChallengeItem {
  token: string;
  url: string;
  expires_in: number;
  scope: string;
  source: string;
  source_label: string;
}

interface PriconneBindJob {
  job_id: string;
  status: "running" | "succeeded" | "failed" | string;
  message: string;
  started_at: number;
  finished_at: number | null;
}

interface PriconneOverviewResponse {
  accounts: PriconneAccountItem[];
  challenges: PriconneChallengeItem[];
  bind_job: PriconneBindJob | null;
}

interface OpenIdGroupItem {
  app_id: string;
  group_openid: string;
  legacy_group: string | null;
  effective_delivery: string;
  official_present: boolean;
  already_linked: boolean;
  bot_online: boolean;
  label: string;
}

interface GroupBindStatus {
  token?: string;
  status: "none" | "pending" | "confirmed" | "rejected" | "expired" | "error" | string;
  detail: string;
  app_id?: string;
  group_openid?: string;
  expires_in?: number;
}

interface OpenIdStatusResponse {
  adapter: string;
  subject_uuid: string;
  bot_id: string;
  platform_id: string;
  legacy_qq: string | null;
  is_official: boolean;
  email_enabled: boolean;
  linked_private: boolean;
  linked_group_count: number;
  linked_groups: OpenIdGroupItem[];
  candidate_groups: OpenIdGroupItem[];
  pending_email: {
    qq: string;
    remaining: number;
    expires_in: number;
  } | null;
  active_group_bind: GroupBindStatus | null;
}

export const SelfServicePage: React.FC<SelfServicePageProps> = ({
  profile,
  onReloadProfile,
}) => {
  const { message } = AntdApp.useApp();
  const directory = useDirectory();
  const [activeTab, setActiveTab] = useState(() => {
    const param = new URLSearchParams(window.location.search).get("tab");
    return param === "priconne" || param === "openid" || param === "lxns"
      ? param
      : "lxns";
  });

  // ── LXNS state ────────────────────────────────────────────────
  const [lxnsData, setLxnsData] = useState<LxnsOverviewResponse | null>(null);
  const [lxnsLoading, setLxnsLoading] = useState(false);
  const [friendCodeForm] = Form.useForm();
  const [friendCodeLoading, setFriendCodeLoading] = useState(false);
  const [oauthStartLoading, setOauthStartLoading] = useState(false);
  const [oauthCompleteLoading, setOauthCompleteLoading] = useState(false);
  const [oauthCodeInput, setOauthCodeInput] = useState("");
  const [oauthState, setOauthState] = useState<LxnsOAuthStatus | null>(null);
  const [lxnsActionKey, setLxnsActionKey] = useState<string | null>(null);

  // ── Priconne state ────────────────────────────────────────────
  const [pcrData, setPcrData] = useState<PriconneOverviewResponse | null>(null);
  const [pcrLoading, setPcrLoading] = useState(false);
  const [pcrBindForm] = Form.useForm();
  const [pcrBindLoading, setPcrBindLoading] = useState(false);
  const [pcrDefaultRef, setPcrDefaultRef] = useState<string | null>(null);
  const [captchaInputs, setCaptchaInputs] = useState<Record<string, string>>({});
  const [captchaSubmitting, setCaptchaSubmitting] = useState<string | null>(null);
  const prevBindStatusRef = useRef<string | null>(null);

  // ── OpenID & group button bind state ──────────────────────────
  const [openIdData, setOpenIdData] = useState<OpenIdStatusResponse | null>(null);
  const [openIdLoading, setOpenIdLoading] = useState(false);
  const [emailReqForm] = Form.useForm();
  const [emailConfirmForm] = Form.useForm();
  const [recoverForm] = Form.useForm();
  const [emailReqLoading, setEmailReqLoading] = useState(false);
  const [emailConfirmLoading, setEmailConfirmLoading] = useState(false);
  const [recoverLoading, setRecoverLoading] = useState(false);
  const [recoverCode, setRecoverCode] = useState<string | null>(null);
  const [emailCooldown, setEmailCooldown] = useState(0);

  const [selectedGroupKey, setSelectedGroupKey] = useState<string | undefined>(undefined);
  const [manualBindingKey, setManualBindingKey] = useState("");
  const [groupBindStartLoading, setGroupBindStartLoading] = useState(false);
  const [groupBindCancelLoading, setGroupBindCancelLoading] = useState(false);
  const [groupBind, setGroupBind] = useState<GroupBindStatus | null>(null);
  const prevGroupBindStatusRef = useRef<string | null>(null);

  // ── Loaders ───────────────────────────────────────────────────
  const loadLxns = useCallback(async (silent = false) => {
    if (!silent) setLxnsLoading(true);
    try {
      const data = await apiRequest<LxnsOverviewResponse>("selfservice/lxns/overview");
      setLxnsData(data);
      setOauthState(data.oauth);
    } catch (err: any) {
      if (!silent) message.error(err.message);
    } finally {
      if (!silent) setLxnsLoading(false);
    }
  }, [message]);

  const loadPriconne = useCallback(async (silent = false) => {
    if (!silent) setPcrLoading(true);
    try {
      const data = await apiRequest<PriconneOverviewResponse>("selfservice/priconne/overview");
      setPcrData(data);
      const nextStatus = data.bind_job?.status || null;
      if (prevBindStatusRef.current === "running" && nextStatus === "succeeded") {
        message.success(data.bind_job?.message || "会战账号绑定成功");
      } else if (prevBindStatusRef.current === "running" && nextStatus === "failed") {
        message.error(data.bind_job?.message || "会战账号绑定失败");
      }
      prevBindStatusRef.current = nextStatus;
    } catch (err: any) {
      if (!silent) message.error(err.message);
    } finally {
      if (!silent) setPcrLoading(false);
    }
  }, [message]);

  const loadOpenId = useCallback(async (silent = false) => {
    if (!silent) setOpenIdLoading(true);
    try {
      const data = await apiRequest<OpenIdStatusResponse>("selfservice/openid/status");
      setOpenIdData(data);
      if (data.active_group_bind) {
        setGroupBind(data.active_group_bind);
        prevGroupBindStatusRef.current = data.active_group_bind.status;
      }
      if (!selectedGroupKey && data.candidate_groups.length > 0) {
        const firstUnlinked = data.candidate_groups.find((g) => !g.already_linked) || data.candidate_groups[0];
        setSelectedGroupKey(`${firstUnlinked.app_id}:${firstUnlinked.group_openid}`);
      }
    } catch (err: any) {
      if (!silent) message.error(err.message);
    } finally {
      if (!silent) setOpenIdLoading(false);
    }
  }, [message, selectedGroupKey]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("oauth") === "bound") {
      params.delete("oauth");
      const nextSearch = params.toString();
      const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ""}${window.location.hash}`;
      window.history.replaceState(null, "", nextUrl);
      message.success("LXNS OAuth 绑定成功");
    }
  }, [message]);

  useEffect(() => {
    if (!profile.bot_online) return;
    loadLxns();
    loadPriconne(true);
    loadOpenId(true);
  }, [profile.bot_online, loadLxns, loadPriconne, loadOpenId]);

  // ── Poll LXNS OAuth while pending ─────────────────────────────
  useEffect(() => {
    if (!oauthState || oauthState.status !== "pending" || !oauthState.state) return;
    const state = oauthState.state;
    const timer = window.setInterval(async () => {
      try {
        const next = await apiRequest<LxnsOAuthStatus>(
          `selfservice/lxns/oauth/status?state=${encodeURIComponent(state)}`,
        );
        setOauthState(next);
        if (next.status === "bound") {
          message.success("LXNS OAuth 绑定成功");
          loadLxns(true);
        } else if (next.status === "error") {
          message.error(next.message || "OAuth 绑定失败");
        }
      } catch {
        // Ignore transient poll errors.
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [oauthState?.status, oauthState?.state, loadLxns, message]);

  // ── Poll Priconne while bind job running or challenges pending ─
  const pcrShouldPoll =
    pcrData?.bind_job?.status === "running" ||
    (pcrData?.challenges?.length || 0) > 0;

  useEffect(() => {
    if (!pcrShouldPoll) return;
    const timer = window.setInterval(() => {
      loadPriconne(true);
    }, 2500);
    return () => window.clearInterval(timer);
  }, [pcrShouldPoll, loadPriconne]);

  // ── Poll Group Button Bind while pending ──────────────────────
  useEffect(() => {
    if (!groupBind || groupBind.status !== "pending" || !groupBind.token) return;
    const token = groupBind.token;
    const timer = window.setInterval(async () => {
      try {
        const next = await apiRequest<GroupBindStatus>(
          `selfservice/openid/group-bind/status?token=${encodeURIComponent(token)}`,
        );
        setGroupBind(next);
        if (prevGroupBindStatusRef.current === "pending" && next.status !== "pending") {
          prevGroupBindStatusRef.current = next.status;
          if (next.status === "confirmed") {
            message.success("群聊身份绑定成功，正在刷新权限状态…");
            await loadOpenId(true);
            await onReloadProfile(true);
          } else if (next.status === "rejected") {
            message.info(next.detail || "已取消群聊绑定");
          } else if (next.status === "expired") {
            message.warning(next.detail || "群聊验证已超时并自动撤回");
          } else if (next.status === "error") {
            message.error(next.detail || "群聊绑定失败");
          }
        }
      } catch {
        // Ignore transient poll errors.
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [groupBind?.status, groupBind?.token, loadOpenId, message, onReloadProfile]);

  // ── Email request cooldown ticker ─────────────────────────────
  useEffect(() => {
    if (emailCooldown <= 0) return;
    const timer = window.setInterval(() => {
      setEmailCooldown((v) => Math.max(0, v - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [emailCooldown > 0]);

  // ── LXNS handlers ─────────────────────────────────────────────
  const handleBindFriendCode = async (values: { friend_code: string }) => {
    setFriendCodeLoading(true);
    try {
      const res = await apiRequest<{ message: string }>(
        "selfservice/lxns/bind-friend-code",
        { friend_code: values.friend_code.trim() },
      );
      friendCodeForm.resetFields();
      message.success(res.message || "好友码绑定成功");
      await loadLxns(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setFriendCodeLoading(false);
    }
  };

  const handleStartOAuth = async () => {
    setOauthStartLoading(true);
    try {
      const res = await apiRequest<{
        state: string;
        bind_uri: string;
        timeout_seconds: number;
      }>("selfservice/lxns/oauth/start", {});
      setOauthState({
        status: "pending",
        message: "请在浏览器中打开下方授权链接，或将授权后的 code / 回调 URL 粘贴到下方完成绑定。",
        account_key: "",
        state: res.state,
        bind_uri: res.bind_uri,
        expires_in: res.timeout_seconds,
      });
      message.success("已生成 OAuth 授权链接");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setOauthStartLoading(false);
    }
  };

  const handleCompleteOAuth = async () => {
    const raw = oauthCodeInput.trim();
    if (!raw) {
      message.warning("请先粘贴授权码或回调 URL");
      return;
    }
    setOauthCompleteLoading(true);
    try {
      const res = await apiRequest<{ message: string; account_key: string }>(
        "selfservice/lxns/oauth/complete",
        {
          state: oauthState?.state || "",
          code_or_url: raw,
        },
      );
      setOauthCodeInput("");
      message.success(res.message || "OAuth 绑定成功");
      await loadLxns(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setOauthCompleteLoading(false);
    }
  };

  const handleLxnsSetDefault = async (accountKey: string) => {
    setLxnsActionKey(accountKey);
    try {
      await apiRequest("selfservice/lxns/default", { account_key: accountKey });
      message.success("默认 LXNS 账号已更新");
      await loadLxns(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setLxnsActionKey(null);
    }
  };

  const handleLxnsUnbind = async () => {
    setLxnsActionKey("__unbind__");
    try {
      const res = await apiRequest<{ message: string }>("selfservice/lxns/unbind", {});
      message.success(res.message || "已解绑 LXNS 账号");
      await loadLxns(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setLxnsActionKey(null);
    }
  };

  // ── Priconne handlers ─────────────────────────────────────────
  const handlePcrBind = async (values: { account: string; password: string }) => {
    setPcrBindLoading(true);
    try {
      const job = await apiRequest<PriconneBindJob>("selfservice/priconne/bind", {
        account: values.account.trim(),
        password: values.password,
      });
      pcrBindForm.resetFields(["password"]);
      prevBindStatusRef.current = job.status;
      setPcrData((prev) =>
        prev ? { ...prev, bind_job: job } : { accounts: [], challenges: [], bind_job: job },
      );
      message.info("已发起登录绑定，如触发极验请在下方的验证码中心完成验证");
      window.setTimeout(() => loadPriconne(true), 800);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setPcrBindLoading(false);
    }
  };

  const handlePcrSetDefault = async (ref: string) => {
    setPcrDefaultRef(ref);
    try {
      await apiRequest("selfservice/priconne/default", { ref });
      message.success("会战默认账号已更新");
      await loadPriconne(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setPcrDefaultRef(null);
    }
  };

  const handleCaptchaSubmit = async (token: string) => {
    const validate = (captchaInputs[token] || "").trim();
    if (!validate) {
      message.warning("请输入人工验证返回的 validate 结果");
      return;
    }
    setCaptchaSubmitting(token);
    try {
      await apiRequest("selfservice/priconne/captcha/submit", { token, validate });
      setCaptchaInputs((prev) => {
        const next = { ...prev };
        delete next[token];
        return next;
      });
      message.success("验证码已提交，正在继续登录…");
      window.setTimeout(() => loadPriconne(true), 1000);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setCaptchaSubmitting(null);
    }
  };

  // ── OpenID handlers ───────────────────────────────────────────
  const handleEmailRequest = async (values: { old_qq: string }) => {
    setEmailReqLoading(true);
    try {
      const res = await apiRequest<{ message: string }>(
        "selfservice/openid/email/request",
        { old_qq: values.old_qq.trim() },
      );
      setEmailCooldown(60);
      message.success(res.message || "验证码邮件已发送");
      await loadOpenId(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setEmailReqLoading(false);
    }
  };

  const handleEmailConfirm = async (values: { code: string }) => {
    setEmailConfirmLoading(true);
    try {
      const res = await apiRequest<{ message: string }>(
        "selfservice/openid/email/confirm",
        { code: values.code.trim() },
      );
      emailConfirmForm.resetFields();
      message.success(res.message || "旧 QQ 认领成功");
      await loadOpenId(true);
      await onReloadProfile(true);
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setEmailConfirmLoading(false);
    }
  };

  const handleRecover = async (values: { old_qq: string }) => {
    setRecoverLoading(true);
    try {
      const res = await apiRequest<{ code: string; message: string }>(
        "selfservice/openid/recover",
        { old_qq: values.old_qq.trim() },
      );
      setRecoverCode(res.code);
      message.success("已生成人工核验申请号");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setRecoverLoading(false);
    }
  };

  const handleStartGroupBind = async (mode: "select" | "manual") => {
    const body: Record<string, string> = {};
    if (mode === "manual") {
      const trimmed = manualBindingKey.trim();
      if (!trimmed) {
        message.warning("请粘贴在目标群聊执行 /openid 返回的个人绑定标识");
        return;
      }
      body.binding_key = trimmed;
    } else {
      if (!selectedGroupKey) {
        message.warning("请先选择目标群聊");
        return;
      }
      const sep = selectedGroupKey.indexOf(":");
      body.app_id = selectedGroupKey.slice(0, sep);
      body.group_openid = selectedGroupKey.slice(sep + 1);
    }

    setGroupBindStartLoading(true);
    try {
      const res = await apiRequest<GroupBindStatus>(
        "selfservice/openid/group-bind/start",
        body,
      );
      setGroupBind(res);
      prevGroupBindStatusRef.current = res.status;
      if (mode === "manual") setManualBindingKey("");
      message.success("验证按钮已发往群聊，请本人尽快在群内点击确认");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setGroupBindStartLoading(false);
    }
  };

  const handleCancelGroupBind = async () => {
    if (!groupBind?.token) return;
    setGroupBindCancelLoading(true);
    try {
      const res = await apiRequest<GroupBindStatus>(
        "selfservice/openid/group-bind/cancel",
        { token: groupBind.token },
      );
      setGroupBind(res);
      prevGroupBindStatusRef.current = res.status;
      message.info("已取消并撤回群聊验证消息");
    } catch (err: any) {
      message.error(err.message);
    } finally {
      setGroupBindCancelLoading(false);
    }
  };

  const pendingChallengesCount = pcrData?.challenges?.length || 0;

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Alert
        type="info"
        showIcon
        message="个人自助工具（替代私聊指令）"
        description="适用于官方私域 Bot 限制好友私聊的场景：所有操作均严格限定为当前已绑定账号本人，密码与授权凭据不会在网页或日志中明文回显。"
      />

      <Tabs
        activeKey={activeTab}
        onChange={(key) => {
          setActiveTab(key);
          if (key === "lxns") loadLxns(true);
          if (key === "priconne") loadPriconne(true);
          if (key === "openid") loadOpenId(true);
        }}
        items={[
          {
            key: "lxns",
            label: (
              <Space size={6}>
                <LinkOutlined />
                <span>舞萌 / 中二 (LXNS)</span>
              </Space>
            ),
            children: (
              <Row gutter={[16, 16]}>
                <Col xs={24} lg={12}>
                  <Card
                    title="已绑定 LXNS 账号"
                    loading={lxnsLoading && !lxnsData}
                    extra={
                      <Space wrap>
                        <Button
                          size="small"
                          icon={<ReloadOutlined />}
                          loading={lxnsLoading}
                          onClick={() => loadLxns(false)}
                        >
                          刷新
                        </Button>
                        {(lxnsData?.accounts?.length || 0) > 0 ? (
                          <Popconfirm
                            title="确定解绑全部 LXNS 账号？"
                            description="解绑后需要重新通过好友码或 OAuth 绑定。"
                            onConfirm={handleLxnsUnbind}
                          >
                            <Button
                              size="small"
                              danger
                              icon={<DisconnectOutlined />}
                              loading={lxnsActionKey === "__unbind__"}
                            >
                              解绑全部
                            </Button>
                          </Popconfirm>
                        ) : null}
                      </Space>
                    }
                  >
                    {lxnsData?.needs_default_choice ? (
                      <Alert
                        type="warning"
                        showIcon
                        style={{ marginBottom: 12 }}
                        message="检测到多个待选择的 LXNS 账号"
                        description="账号合并后存在多个 LXNS 账号，请点击下方对应账号的「设为默认」以恢复查分。"
                      />
                    ) : null}

                    {(lxnsData?.accounts?.length || 0) > 0 ? (
                      <List
                        dataSource={lxnsData?.accounts || []}
                        renderItem={(acc) => (
                          <List.Item
                            actions={[
                              acc.is_default ? (
                                <Tag key="def" color="success" icon={<CheckCircleOutlined />}>
                                  当前默认
                                </Tag>
                              ) : (
                                <Button
                                  key="set"
                                  size="small"
                                  type="link"
                                  loading={lxnsActionKey === acc.account_key}
                                  onClick={() => handleLxnsSetDefault(acc.account_key)}
                                >
                                  设为默认
                                </Button>
                              ),
                            ]}
                          >
                            <List.Item.Meta
                              title={
                                <Space wrap size={6}>
                                  <Text strong className="dr-mono">
                                    {acc.account_key}
                                  </Text>
                                  {acc.maimai_name ? <Tag color="blue">{acc.maimai_name}</Tag> : null}
                                  {acc.chunithm_name ? <Tag color="purple">{acc.chunithm_name}</Tag> : null}
                                </Space>
                              }
                              description={
                                <Space wrap size={[12, 4]}>
                                  {acc.maimai_friend_code ? (
                                    <Text type="secondary">舞萌好友码：{acc.maimai_friend_code}</Text>
                                  ) : null}
                                  {acc.chunithm_friend_code ? (
                                    <Text type="secondary">中二好友码：{acc.chunithm_friend_code}</Text>
                                  ) : null}
                                  {!acc.maimai_friend_code && !acc.chunithm_friend_code ? (
                                    <Text type="secondary">{acc.account_name || "已绑定账号"}</Text>
                                  ) : null}
                                </Space>
                              }
                            />
                          </List.Item>
                        )}
                      />
                    ) : (
                      <Empty description="尚未绑定 LXNS 账号" />
                    )}
                  </Card>
                </Col>

                <Col xs={24} lg={12}>
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card title="OAuth 授权绑定（推荐，支持完整查分）">
                      {lxnsData && !lxnsData.oauth_available ? (
                        <Alert
                          type="warning"
                          showIcon
                          message="服务端未配置 LXNS OAuth 回调地址，请使用下方好友码绑定。"
                        />
                      ) : (
                        <Space direction="vertical" size={12} style={{ width: "100%" }}>
                          <Button
                            type="primary"
                            icon={<LinkOutlined />}
                            loading={oauthStartLoading}
                            onClick={handleStartOAuth}
                          >
                            {oauthState?.status === "pending"
                              ? "重新生成 OAuth 授权链接"
                              : "生成 OAuth 授权链接"}
                          </Button>

                          {oauthState && oauthState.status !== "none" ? (
                            <Alert
                              type={
                                oauthState.status === "bound"
                                  ? "success"
                                  : oauthState.status === "error"
                                    ? "error"
                                    : "info"
                              }
                              showIcon
                              message={
                                oauthState.status === "pending"
                                  ? "等待 OAuth 授权完成（自动轮询中…）"
                                  : oauthState.status === "bound"
                                    ? `OAuth 绑定成功${oauthState.account_key ? `（${oauthState.account_key}）` : ""}`
                                    : "OAuth 绑定失败"
                              }
                              description={
                                <Space direction="vertical" size={10} style={{ width: "100%", marginTop: 6 }}>
                                  {oauthState.message ? <Text>{oauthState.message}</Text> : null}
                                  {oauthState.bind_uri ? (
                                    <Space wrap>
                                      <Button
                                        type="primary"
                                        size="small"
                                        href={oauthState.bind_uri}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                      >
                                        打开 LXNS 授权页面
                                      </Button>
                                      <Button
                                        size="small"
                                        icon={<CopyOutlined />}
                                        onClick={async () => {
                                          await copyText(oauthState.bind_uri);
                                          message.success("已复制授权链接");
                                        }}
                                      >
                                        复制链接
                                      </Button>
                                    </Space>
                                  ) : null}
                                </Space>
                              }
                            />
                          ) : null}

                          <Divider style={{ margin: "4px 0" }} plain>
                            未配置自动回调？可手动粘贴授权码或回调 URL
                          </Divider>
                          <Space.Compact style={{ width: "100%" }}>
                            <Input
                              value={oauthCodeInput}
                              onChange={(e) => setOauthCodeInput(e.target.value)}
                              placeholder="粘贴 code 或包含 ?code=... 的完整回调 URL"
                            />
                            <Button
                              type="primary"
                              loading={oauthCompleteLoading}
                              onClick={handleCompleteOAuth}
                            >
                              提交授权码
                            </Button>
                          </Space.Compact>
                        </Space>
                      )}
                    </Card>

                    <Card title="舞萌好友码绑定">
                      <Form
                        form={friendCodeForm}
                        layout="vertical"
                        onFinish={handleBindFriendCode}
                        requiredMark={false}
                      >
                        <Form.Item
                          label="舞萌 DX 好友码"
                          name="friend_code"
                          rules={[{ required: true, message: "请输入好友码" }]}
                        >
                          <Input placeholder="例如 123456789012345" />
                        </Form.Item>
                        <Button type="primary" htmlType="submit" loading={friendCodeLoading}>
                          绑定好友码
                        </Button>
                      </Form>
                    </Card>
                  </Space>
                </Col>
              </Row>
            ),
          },
          {
            key: "priconne",
            label: (
              <Space size={6}>
                <KeyOutlined />
                <span>公主连结会战</span>
                {pendingChallengesCount > 0 ? (
                  <Badge count={pendingChallengesCount} size="small" />
                ) : null}
              </Space>
            ),
            children: (
              <Space direction="vertical" size={16} style={{ width: "100%" }}>
                <Card
                  title={
                    <Space>
                      <SafetyCertificateOutlined />
                      <span>待处理极验验证码中心</span>
                      {pendingChallengesCount > 0 ? (
                        <Tag color="processing">{pendingChallengesCount} 项待验证</Tag>
                      ) : null}
                    </Space>
                  }
                  extra={
                    <Button
                      size="small"
                      icon={<ReloadOutlined />}
                      loading={pcrLoading}
                      onClick={() => loadPriconne(false)}
                    >
                      刷新验证码
                    </Button>
                  }
                >
                  <Paragraph type="secondary" style={{ marginBottom: 12 }}>
                    无论是下方网页绑定会战账号，还是在群内开启「出刀监控」触发的极验登录验证，都会实时出现在这里。点击验证链接完成拼图后，将返回的{" "}
                    <Text code>validate</Text> 字符串粘贴提交即可。
                  </Paragraph>

                  {(pcrData?.challenges?.length || 0) > 0 ? (
                    <Space direction="vertical" size={12} style={{ width: "100%" }}>
                      {(pcrData?.challenges || []).map((ch) => (
                        <Card
                          key={ch.token}
                          size="small"
                          style={{
                            background: "var(--dr-surface-tint)",
                            borderColor: "var(--dr-surface-tint-border)",
                          }}
                        >
                          <Space direction="vertical" size={10} style={{ width: "100%" }}>
                            <Space wrap style={{ justifyContent: "space-between", width: "100%" }}>
                              <Space wrap>
                                <Tag color={ch.source === "web" ? "blue" : "purple"}>
                                  {ch.source_label}
                                </Tag>
                                <Text className="dr-mono" type="secondary">
                                  编号：{ch.token}
                                </Text>
                              </Space>
                              <Tag color="warning">剩余约 {ch.expires_in} 秒</Tag>
                            </Space>

                            <Space wrap>
                              <Button
                                type="primary"
                                size="small"
                                href={ch.url}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                打开极验验证链接
                              </Button>
                              <Button
                                size="small"
                                icon={<CopyOutlined />}
                                onClick={async () => {
                                  await copyText(ch.url);
                                  message.success("已复制极验链接");
                                }}
                              >
                                复制链接
                              </Button>
                            </Space>

                            <Space.Compact style={{ width: "100%" }}>
                              <Input
                                value={captchaInputs[ch.token] || ""}
                                onChange={(e) =>
                                  setCaptchaInputs((prev) => ({
                                    ...prev,
                                    [ch.token]: e.target.value,
                                  }))
                                }
                                placeholder="粘贴验证完成后的 validate 结果"
                              />
                              <Button
                                type="primary"
                                loading={captchaSubmitting === ch.token}
                                onClick={() => handleCaptchaSubmit(ch.token)}
                              >
                                提交验证
                              </Button>
                            </Space.Compact>
                          </Space>
                        </Card>
                      ))}
                    </Space>
                  ) : (
                    <Empty
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description="当前没有待处理的极验验证码"
                    />
                  )}
                </Card>

                <Row gutter={[16, 16]}>
                  <Col xs={24} lg={12}>
                    <Card title="已绑定会战账号" loading={pcrLoading && !pcrData}>
                      {(pcrData?.accounts?.length || 0) > 0 ? (
                        <List
                          dataSource={pcrData?.accounts || []}
                          renderItem={(acc) => (
                            <List.Item
                              actions={[
                                acc.preferred ? (
                                  <Tag key="def" color="success" icon={<CheckCircleOutlined />}>
                                    默认监控账号
                                  </Tag>
                                ) : (
                                  <Button
                                    key="set"
                                    size="small"
                                    type="link"
                                    loading={pcrDefaultRef === acc.ref}
                                    onClick={() => handlePcrSetDefault(acc.ref)}
                                  >
                                    设为默认
                                  </Button>
                                ),
                              ]}
                            >
                              <List.Item.Meta
                                title={
                                  <Space wrap>
                                    <Text strong>{acc.name || `UID ${acc.uid}`}</Text>
                                    <Tag>{acc.uid}</Tag>
                                  </Space>
                                }
                                description={
                                  <Text type="secondary" className="dr-mono">
                                    编号：{shortUuid(acc.ref)}
                                  </Text>
                                }
                              />
                            </List.Item>
                          )}
                        />
                      ) : (
                        <Empty description="尚未绑定会战账号" />
                      )}
                    </Card>
                  </Col>

                  <Col xs={24} lg={12}>
                    <Card title="绑定新会战账号">
                      <Alert
                        type="info"
                        showIcon
                        style={{ marginBottom: 14 }}
                        message="凭据将使用服务端密钥加密保存，页面与日志均不会明文回显密码或 access_key。"
                      />

                      {pcrData?.bind_job ? (
                        <Alert
                          style={{ marginBottom: 14 }}
                          showIcon
                          type={
                            pcrData.bind_job.status === "succeeded"
                              ? "success"
                              : pcrData.bind_job.status === "failed"
                                ? "error"
                                : "info"
                          }
                          message={
                            pcrData.bind_job.status === "running"
                              ? "正在登录绑定中（自动轮询状态…）"
                              : pcrData.bind_job.status === "succeeded"
                                ? "最近一次绑定成功"
                                : "最近一次绑定失败"
                          }
                          description={pcrData.bind_job.message}
                        />
                      ) : null}

                      <Form
                        form={pcrBindForm}
                        layout="vertical"
                        onFinish={handlePcrBind}
                        requiredMark={false}
                      >
                        <Form.Item
                          label="B 站游戏账号"
                          name="account"
                          rules={[{ required: true, message: "请输入游戏账号" }]}
                        >
                          <Input autoComplete="username" placeholder="手机号 / 邮箱 / B站账号" />
                        </Form.Item>
                        <Form.Item
                          label="密码"
                          name="password"
                          rules={[{ required: true, message: "请输入密码" }]}
                        >
                          <Input.Password autoComplete="current-password" placeholder="请输入密码" />
                        </Form.Item>
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={pcrBindLoading || pcrData?.bind_job?.status === "running"}
                        >
                          发起登录绑定
                        </Button>
                      </Form>
                    </Card>
                  </Col>
                </Row>
              </Space>
            ),
          },
          {
            key: "openid",
            label: (
              <Space size={6}>
                <TeamOutlined />
                <span>OpenID、旧 QQ 认领与群聊绑定</span>
              </Space>
            ),
            children: (
              <Row gutter={[16, 16]}>
                <Col xs={24} lg={12}>
                  <Space direction="vertical" size={16} style={{ width: "100%" }}>
                    <Card
                      title="OpenID 身份与绑定状态"
                      loading={openIdLoading && !openIdData}
                      extra={
                        <Button
                          size="small"
                          icon={<ReloadOutlined />}
                          loading={openIdLoading}
                          onClick={() => loadOpenId(false)}
                        >
                          刷新
                        </Button>
                      }
                    >
                      <Descriptions column={1} size="small" bordered>
                        <Descriptions.Item label="当前适配器">
                          {openIdData?.adapter || profile.binding?.primary_adapter || "—"}
                        </Descriptions.Item>
                        <Descriptions.Item label="用户 UUID">
                          <Text copyable={{ text: openIdData?.subject_uuid || "" }}>
                            {shortUuid(openIdData?.subject_uuid)}
                          </Text>
                        </Descriptions.Item>
                        <Descriptions.Item label="已关联旧 QQ">
                          {openIdData?.legacy_qq ? (
                            <Tag color="success">{openIdData.legacy_qq}</Tag>
                          ) : (
                            <Tag color="warning">尚未关联</Tag>
                          )}
                        </Descriptions.Item>
                        <Descriptions.Item label="官方私聊关联">
                          {openIdData?.linked_private ? (
                            <Tag color="blue">已关联</Tag>
                          ) : (
                            <Text type="secondary">未关联</Text>
                          )}
                        </Descriptions.Item>
                        <Descriptions.Item label="已关联官方群">
                          {(openIdData?.linked_groups?.length || 0) > 0 ? (
                            <Space wrap size={[6, 6]}>
                              {(openIdData?.linked_groups || []).map((g) => {
                                const dirName = directory.groupName(g.group_openid, g.legacy_group);
                                const label =
                                  dirName && isPlaceholderGroupName(g.label, g.group_openid)
                                    ? dirName
                                    : g.label;
                                return (
                                  <Tag key={`${g.app_id}:${g.group_openid}`} color="cyan">
                                    {label}（{g.effective_delivery}）
                                  </Tag>
                                );
                              })}
                            </Space>
                          ) : (
                            <Text type="secondary">暂未关联官方群身份</Text>
                          )}
                        </Descriptions.Item>
                      </Descriptions>
                    </Card>

                    <Card
                      title={
                        <Space>
                          <TeamOutlined />
                          <span>官方群聊交互按钮绑定</span>
                        </Space>
                      }
                    >
                      <Paragraph type="secondary" style={{ marginBottom: 12 }}>
                        Bot 将主动向目标群发送一条<strong>仅你本人可点击</strong>的确认按钮消息（90 秒内有效），点击确认、取消或超时后均会自动撤回消息。
                      </Paragraph>

                      {groupBind && groupBind.status !== "none" ? (
                        <Alert
                          style={{ marginBottom: 14 }}
                          showIcon
                          type={
                            groupBind.status === "confirmed"
                              ? "success"
                              : groupBind.status === "pending"
                                ? "info"
                                : groupBind.status === "error"
                                  ? "error"
                                  : "warning"
                          }
                          message={
                            groupBind.status === "pending"
                              ? `等待你在群内点击确认按钮（剩余约 ${groupBind.expires_in || 0} 秒）`
                              : groupBind.status === "confirmed"
                                ? "群聊身份绑定成功"
                                : groupBind.status === "expired"
                                  ? "群聊验证已超时失效"
                                  : groupBind.status === "rejected"
                                    ? "已取消群聊绑定"
                                    : "群聊绑定出错"
                          }
                          description={
                            <Space direction="vertical" size={8} style={{ width: "100%", marginTop: 4 }}>
                              <Text>{groupBind.detail}</Text>
                              {groupBind.status === "pending" ? (
                                <Button
                                  size="small"
                                  danger
                                  icon={<StopOutlined />}
                                  loading={groupBindCancelLoading}
                                  onClick={handleCancelGroupBind}
                                >
                                  取消并撤回群消息
                                </Button>
                              ) : null}
                            </Space>
                          }
                        />
                      ) : null}

                      {(openIdData?.candidate_groups?.length || 0) > 0 ? (
                        <Space direction="vertical" size={10} style={{ width: "100%", marginBottom: 14 }}>
                          <Text strong>方式一：从已识别的本人官方群选择</Text>
                          <Select
                            style={{ width: "100%" }}
                            placeholder="选择目标官方群"
                            value={selectedGroupKey}
                            onChange={setSelectedGroupKey}
                            options={(openIdData?.candidate_groups || []).map((g) => {
                              const dirName = directory.groupName(g.group_openid, g.legacy_group);
                              const label =
                                dirName && isPlaceholderGroupName(g.label, g.group_openid)
                                  ? dirName
                                  : g.label;
                              return {
                                value: `${g.app_id}:${g.group_openid}`,
                                disabled: !g.bot_online,
                                label: `${label}${g.already_linked ? "（已关联）" : ""}${!g.bot_online ? "（Bot 离线）" : ""}`,
                              };
                            })}
                          />
                          <Button
                            type="primary"
                            icon={<SendOutlined />}
                            loading={groupBindStartLoading}
                            disabled={groupBind?.status === "pending"}
                            onClick={() => handleStartGroupBind("select")}
                          >
                            发送群验证按钮
                          </Button>
                        </Space>
                      ) : (
                        <Alert
                          type="info"
                          showIcon
                          style={{ marginBottom: 14 }}
                          message="暂未自动识别到待关联的官方群"
                          description="在目标群发言一次，或直接发送 /openid 复制个人绑定标识粘贴到下方即可发起按钮验证。"
                        />
                      )}

                      <Divider style={{ margin: "10px 0" }} plain>
                        方式二：粘贴群内 /openid 个人绑定标识
                      </Divider>
                      <Space.Compact style={{ width: "100%" }}>
                        <Input
                          value={manualBindingKey}
                          onChange={(e) => setManualBindingKey(e.target.value)}
                          placeholder='例如 ["appId","group","groupOpenId","memberOpenId"]'
                        />
                        <Button
                          type="primary"
                          loading={groupBindStartLoading}
                          disabled={groupBind?.status === "pending"}
                          onClick={() => handleStartGroupBind("manual")}
                        >
                          发送验证按钮
                        </Button>
                      </Space.Compact>
                    </Card>
                  </Space>
                </Col>

                <Col xs={24} lg={12}>
                  <Card
                    title={
                      <Space>
                        <MailOutlined />
                        <span>旧 QQ 邮箱自助认领</span>
                      </Space>
                    }
                  >
                    {openIdData && !openIdData.is_official ? (
                      <Alert
                        type="success"
                        showIcon
                        message="当前账号已直接关联数字 QQ"
                        description="无需通过 QQ 邮箱认领旧 QQ 身份；如需绑定某个官方群身份，请使用左侧「方式二」粘贴群内 /openid 个人绑定标识。"
                      />
                    ) : (
                      <Space direction="vertical" size={16} style={{ width: "100%" }}>
                        {openIdData?.legacy_qq ? (
                          <Alert
                            type="success"
                            showIcon
                            message={`已关联旧 QQ：${openIdData.legacy_qq}`}
                            description="你的历史数据、权限与群身份已与该旧 QQ 互通。"
                          />
                        ) : null}

                        {openIdData && !openIdData.email_enabled ? (
                          <Alert
                            type="warning"
                            showIcon
                            message="服务端尚未启用 QQ 邮箱发信"
                            description="请联系管理员配置 openid_mail，或展开下方「人工核验申请」获取申请号交由管理员处理。"
                          />
                        ) : (
                          <>
                            {openIdData?.pending_email ? (
                              <Alert
                                type="info"
                                showIcon
                                message={`待验证邮箱：${openIdData.pending_email.qq}@qq.com`}
                                description={`剩余尝试次数 ${openIdData.pending_email.remaining} 次，约 ${Math.ceil(openIdData.pending_email.expires_in / 60)} 分钟后过期。`}
                              />
                            ) : null}

                            <Form
                              form={emailReqForm}
                              layout="vertical"
                              onFinish={handleEmailRequest}
                              requiredMark={false}
                            >
                              <Form.Item
                                label="第一步：输入旧 QQ 号并发送验证码到对应 QQ 邮箱"
                                name="old_qq"
                                rules={[
                                  { required: true, message: "请输入旧 QQ 号" },
                                  { pattern: /^[1-9][0-9]{4,18}$/, message: "请输入有效的数字 QQ 号" },
                                ]}
                              >
                                <Input placeholder="验证码将发送至 <旧QQ号>@qq.com" />
                              </Form.Item>
                              <Button
                                type="primary"
                                htmlType="submit"
                                loading={emailReqLoading}
                                disabled={emailCooldown > 0}
                              >
                                {emailCooldown > 0
                                  ? `已发送（${emailCooldown}s 后可重发）`
                                  : "发送邮箱验证码"}
                              </Button>
                            </Form>

                            <Divider style={{ margin: "4px 0" }} />

                            <Form
                              form={emailConfirmForm}
                              layout="vertical"
                              onFinish={handleEmailConfirm}
                              requiredMark={false}
                            >
                              <Form.Item
                                label="第二步：填写邮件中的 6 位数字验证码"
                                name="code"
                                rules={[
                                  { required: true, message: "请输入 6 位数字验证码" },
                                  { pattern: /^[0-9]{6}$/, message: "验证码应为 6 位数字" },
                                ]}
                              >
                                <Input maxLength={6} placeholder="例如 123456" className="dr-mono" />
                              </Form.Item>
                              <Button
                                type="primary"
                                htmlType="submit"
                                loading={emailConfirmLoading}
                              >
                                确认认领旧 QQ
                              </Button>
                            </Form>
                          </>
                        )}

                        <Collapse
                          size="small"
                          items={[
                            {
                              key: "recover",
                              label: "收不到邮件？发起人工核验申请（/openid recover）",
                              children: (
                                <Space direction="vertical" size={10} style={{ width: "100%" }}>
                                  <Form
                                    form={recoverForm}
                                    layout="vertical"
                                    onFinish={handleRecover}
                                    requiredMark={false}
                                  >
                                    <Form.Item
                                      label="需要认领的旧 QQ 号"
                                      name="old_qq"
                                      rules={[
                                        { required: true, message: "请输入旧 QQ 号" },
                                        { pattern: /^[1-9][0-9]{4,18}$/, message: "请输入有效的数字 QQ 号" },
                                      ]}
                                    >
                                      <Input placeholder="输入旧 QQ 号生成人工核验申请号" />
                                    </Form.Item>
                                    <Button htmlType="submit" loading={recoverLoading}>
                                      生成人工核验申请号
                                    </Button>
                                  </Form>
                                  {recoverCode ? (
                                    <Alert
                                      type="success"
                                      showIcon
                                      message="请将以下申请号提供给管理员核验"
                                      description={
                                        <Text copyable={{ text: recoverCode }} className="dr-mono">
                                          {recoverCode}
                                        </Text>
                                      }
                                    />
                                  ) : null}
                                </Space>
                              ),
                            },
                          ]}
                        />
                      </Space>
                    )}
                  </Card>
                </Col>
              </Row>
            ),
          },
        ]}
      />
    </Space>
  );
};
