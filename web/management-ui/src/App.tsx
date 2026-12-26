import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  App as AntdApp,
  Avatar,
  Badge,
  Breadcrumb,
  Button,
  Drawer,
  Dropdown,
  Grid,
  Layout,
  Menu,
  Result,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import {
  ControlOutlined,
  LogoutOutlined,
  MenuOutlined,
  ReloadOutlined,
  SafetyOutlined,
  TagsOutlined,
  TeamOutlined,
  ToolOutlined,
  TrophyOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { apiRequest, setUnauthorizedHandler } from "./api/client";
import { onManagementEvent, startEventStream, stopEventStream } from "./api/events";
import { AuthPage } from "./pages/AuthPage";
import { AccountPage } from "./pages/AccountPage";
import { SelfServicePage } from "./pages/SelfServicePage";
import { ClanbattlePage } from "./pages/ClanbattlePage";
import { AliasesPage } from "./pages/AliasesPage";
import { TournamentPage } from "./pages/TournamentPage";
import { PermissionsPage } from "./pages/PermissionsPage";
import { OpsPage } from "./pages/OpsPage";
import { ThemeModeControl } from "./theme";
import { MODULE_META, type ModuleId, type Profile } from "./types";

const { Header, Sider, Content } = Layout;
const { Text } = Typography;

const MODULE_ORDER: ModuleId[] = [
  "account",
  "selfservice",
  "clanbattle",
  "aliases",
  "tournament",
  "permissions",
  "ops",
];

const MODULE_ICONS: Record<ModuleId, React.ReactNode> = {
  account: <UserOutlined />,
  selfservice: <ToolOutlined />,
  clanbattle: <TeamOutlined />,
  aliases: <TagsOutlined />,
  tournament: <TrophyOutlined />,
  permissions: <SafetyOutlined />,
  ops: <ControlOutlined />,
};

function parseRoute(pathname: string): ModuleId | "login" | "root" | "unknown" {
  const clean = pathname.replace(/\/+$/, "") || "/";
  if (clean === "/manage") return "root";
  if (clean === "/manage/login") return "login";
  if (clean === "/manage/account") return "account";
  if (clean === "/manage/selfservice") return "selfservice";
  if (clean === "/manage/clanbattle") return "clanbattle";
  if (clean === "/manage/aliases") return "aliases";
  if (clean === "/manage/tournament") return "tournament";
  if (clean === "/manage/permissions") return "permissions";
  if (clean === "/manage/ops") return "ops";
  return "unknown";
}

function defaultModuleFor(profile: Profile): ModuleId {
  if (!profile.bound) return "account";
  for (const id of ["clanbattle", "aliases", "tournament", "permissions", "ops", "selfservice"] as ModuleId[]) {
    if ((profile.modules || []).includes(id)) return id;
  }
  return "account";
}

export default function App() {
  const { message } = AntdApp.useApp();
  const screens = Grid.useBreakpoint();
  const isMobile = !screens.md;

  const [booting, setBooting] = useState(true);
  const [profile, setProfile] = useState<Profile | null>(null);
  const profileRef = useRef<Profile | null>(null);
  profileRef.current = profile;
  const [authNotice, setAuthNotice] = useState<{ text: string; isError: boolean } | null>(null);
  const [route, setRoute] = useState<ModuleId | "login" | "root" | "unknown">(() =>
    parseRoute(window.location.pathname),
  );
  const [collapsed, setCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [refreshingProfile, setRefreshingProfile] = useState(false);

  const navigate = useCallback((next: ModuleId | "login", replace = false) => {
    const path = next === "login" ? "/manage/login/" : MODULE_META[next].path;
    if (window.location.pathname !== path) {
      if (replace) window.history.replaceState(null, "", path);
      else window.history.pushState(null, "", path);
    }
    setRoute(next);
    setMobileMenuOpen(false);
  }, []);

  const enterUnauthenticated = useCallback(
    (reason = "", isError = false) => {
      setProfile(null);
      setAuthNotice(reason ? { text: reason, isError } : null);
      navigate("login", true);
    },
    [navigate],
  );

  useEffect(() => {
    setUnauthorizedHandler((reason) => enterUnauthenticated(reason || "登录已过期，请重新登录。", true));
    return () => setUnauthorizedHandler(null);
  }, [enterUnauthenticated]);

  const authenticated = Boolean(profile);
  useEffect(() => {
    if (!authenticated) {
      stopEventStream();
      return;
    }
    startEventStream();
    const offStatus = onManagementEvent("bot_status", (ev) => {
      const current = profileRef.current;
      const shouldRefreshProfile = Boolean(
        current && ev.bot_online && (!current.bot_online || current.permissions_stale),
      );
      setProfile((prev) =>
        prev && prev.bot_online !== ev.bot_online
          ? { ...prev, bot_online: ev.bot_online }
          : prev,
      );
      if (shouldRefreshProfile) {
        apiRequest<Profile>("me", undefined, { silentAuth: true })
          .then((next) => setProfile(next))
          .catch(() => {});
      }
    });
    const offPerms = onManagementEvent("permissions", () => {
      apiRequest<Profile>("me", undefined, { silentAuth: true })
        .then((next) => setProfile(next))
        .catch(() => {});
    });
    return () => {
      offStatus();
      offPerms();
      stopEventStream();
    };
  }, [authenticated]);

  const reloadProfile = useCallback(
    async (force = false) => {
      setRefreshingProfile(true);
      try {
        const next = await apiRequest<Profile>(`me${force ? "?refresh=1" : ""}`);
        setProfile(next);
        if (force) message.success("权限状态已刷新");
      } catch (err: any) {
        if (err?.status !== 401) message.error(err.message);
      } finally {
        setRefreshingProfile(false);
      }
    },
    [message],
  );

  useEffect(() => {
    let alive = true;
    apiRequest<Profile>("me", undefined, { silentAuth: true })
      .then((data) => {
        if (!alive) return;
        setProfile(data);
        const parsed = parseRoute(window.location.pathname);
        if (parsed === "root" || parsed === "login") {
          const target = defaultModuleFor(data);
          window.history.replaceState(null, "", MODULE_META[target].path);
          setRoute(target);
        } else {
          setRoute(parsed);
        }
      })
      .catch((err: any) => {
        if (!alive) return;
        if (err?.status === 401) {
          enterUnauthenticated("", false);
        } else {
          enterUnauthenticated(err.message || "无法读取登录状态", true);
        }
      })
      .finally(() => {
        if (alive) setBooting(false);
      });
    return () => {
      alive = false;
    };
  }, [enterUnauthenticated]);

  useEffect(() => {
    const onPopState = () => {
      const parsed = parseRoute(window.location.pathname);
      if (!profile) {
        setRoute("login");
        return;
      }
      if (parsed === "root" || parsed === "login") {
        navigate(defaultModuleFor(profile), true);
      } else {
        setRoute(parsed);
      }
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [profile, navigate]);

  const handleLogout = async () => {
    try {
      await apiRequest("auth/logout", {}, { silentAuth: true });
    } catch {
      // Ignore logout network error and clear local state.
    }
    enterUnauthenticated("已退出登录。", false);
  };

  if (booting) {
    return (
      <div className="dr-auth-shell">
        <Spin size="large" tip="正在加载管理工作台…" />
      </div>
    );
  }

  if (!profile) {
    return (
      <AuthPage
        initialNotice={authNotice}
        onAuthenticated={(next) => {
          setAuthNotice(null);
          setProfile(next);
          navigate(defaultModuleFor(next), true);
        }}
      />
    );
  }

  const availableModules: ModuleId[] = ["account"];
  if (profile.bound) {
    for (const id of MODULE_ORDER) {
      if (id !== "account" && (profile.modules || []).includes(id)) {
        availableModules.push(id);
      }
    }
  }

  const activeModule: ModuleId | null =
    route !== "unknown" && route !== "login" && route !== "root" ? route : null;
  const isAllowed = activeModule !== null && availableModules.includes(activeModule);
  const activeMeta = activeModule ? MODULE_META[activeModule] : null;

  const menuItems = availableModules.map((id) => ({
    key: id,
    icon: MODULE_ICONS[id],
    label: MODULE_META[id].title,
  }));

  const siderContent = (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      <div className="dr-brand">
        <div className="dr-brand-mark">DR</div>
        {!collapsed || isMobile ? (
          <div style={{ lineHeight: 1.25 }}>
            <div style={{ fontWeight: 700, fontSize: 15 }}>DreamRain</div>
            <div style={{ fontSize: 11, color: "rgba(255,255,255,0.6)" }}>
              管理工作台
            </div>
          </div>
        ) : null}
      </div>
      <div style={{ flex: 1, overflowY: "auto", padding: "12px 0" }}>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={activeModule ? [activeModule] : []}
          items={menuItems}
          onClick={({ key }) => navigate(key as ModuleId)}
        />
      </div>
      {!collapsed || isMobile ? (
        <div className="dr-sider-foot">
          独立账号认证
          <br />
          QQ / OpenID 机器人核验
        </div>
      ) : null}
    </div>
  );

  const displayName = profile.user?.display_name || profile.user?.username || "用户";

  const renderPage = () => {
    if (route === "unknown" || !activeModule) {
      return (
        <Result
          status="404"
          title="页面不存在"
          subTitle="你访问的管理后台路径无效。"
          extra={
            <Button type="primary" onClick={() => navigate(defaultModuleFor(profile))}>
              返回首页
            </Button>
          }
        />
      );
    }
    if (!isAllowed) {
      return (
        <Result
          status="403"
          title="暂无访问权限"
          subTitle={
            profile.bound
              ? "当前绑定的 QQ / OpenID 身份暂无此模块权限，请联系管理员授权后刷新权限。"
              : "请先在账号中心绑定 QQ / OpenID 身份。"
          }
          extra={
            <Space>
              <Button type="primary" onClick={() => navigate("account")}>
                前往账号中心
              </Button>
              <Button onClick={() => reloadProfile(true)} loading={refreshingProfile}>
                刷新权限
              </Button>
            </Space>
          }
        />
      );
    }
    if (activeModule === "account") {
      return (
        <AccountPage
          profile={profile}
          onProfileChange={setProfile}
          onReloadProfile={reloadProfile}
        />
      );
    }
    if (activeModule === "selfservice") {
      return (
        <SelfServicePage
          profile={profile}
          onReloadProfile={reloadProfile}
        />
      );
    }
    if (activeModule === "clanbattle") {
      return <ClanbattlePage profile={profile} />;
    }
    if (activeModule === "aliases") {
      return <AliasesPage />;
    }
    if (activeModule === "tournament") {
      return <TournamentPage />;
    }
    if (activeModule === "ops") {
      return <OpsPage profile={profile} />;
    }
    return <PermissionsPage profile={profile} onReloadProfile={reloadProfile} />;
  };

  return (
    <Layout style={{ minHeight: "100vh" }}>
      {!isMobile ? (
        <Sider
          collapsible
          collapsed={collapsed}
          onCollapse={setCollapsed}
          width={228}
          style={{
            position: "sticky",
            top: 0,
            height: "100vh",
            left: 0,
          }}
        >
          {siderContent}
        </Sider>
      ) : (
        <Drawer
          placement="left"
          open={mobileMenuOpen}
          onClose={() => setMobileMenuOpen(false)}
          width={240}
          styles={{ body: { padding: 0, background: "var(--dr-sider-bg)" } }}
          closable={false}
        >
          {siderContent}
        </Drawer>
      )}

      <Layout style={{ minWidth: 0 }}>
        <Header
          style={{
            position: "sticky",
            top: 0,
            zIndex: 20,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: isMobile ? "0 12px" : "0 24px",
            borderBottom: "1px solid var(--dr-header-border)",
            height: 60,
            gap: 12,
          }}
        >
          <Space align="center" size={12} style={{ minWidth: 0 }}>
            {isMobile ? (
              <Button
                type="text"
                icon={<MenuOutlined />}
                onClick={() => setMobileMenuOpen(true)}
              />
            ) : null}
            <Breadcrumb
              items={[
                { title: "DreamRain" },
                { title: activeMeta?.title || "管理工作台" },
              ]}
            />
          </Space>

          <Space size={isMobile ? 8 : 12} style={{ flexShrink: 0 }}>
            <Tag
              color={profile.bot_online ? "success" : "warning"}
              style={{ marginInlineEnd: 0 }}
            >
              <Badge
                status={profile.bot_online ? "success" : "warning"}
                text={profile.bot_online ? "Bot 在线" : "Bot 离线"}
              />
            </Tag>
            <ThemeModeControl compact={isMobile} />
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={refreshingProfile}
              onClick={() => reloadProfile(true)}
            >
              {isMobile ? "" : "刷新权限"}
            </Button>
            <Dropdown
              menu={{
                items: [
                  {
                    key: "account",
                    icon: <UserOutlined />,
                    label: "账号中心",
                    onClick: () => navigate("account"),
                  },
                  { type: "divider" },
                  {
                    key: "logout",
                    icon: <LogoutOutlined />,
                    label: "退出登录",
                    danger: true,
                    onClick: handleLogout,
                  },
                ],
              }}
            >
              <Space style={{ cursor: "pointer" }}>
                <Avatar size="small" style={{ backgroundColor: "#2b5ce6" }}>
                  {displayName.slice(0, 1).toUpperCase()}
                </Avatar>
                {!isMobile ? <Text strong>{displayName}</Text> : null}
              </Space>
            </Dropdown>
          </Space>
        </Header>

        <Content style={{ padding: isMobile ? 12 : 24, maxWidth: 1680, width: "100%", minWidth: 0, margin: "0 auto" }}>
          {!profile.bot_online ? (
            <Alert
              type="warning"
              showIcon
              message="Bot 当前离线：已同步页面仍可只读查看本地快照，实时查询与写操作暂不可用。"
              style={{ marginBottom: 16 }}
            />
          ) : profile.permissions_stale ? (
            <Alert
              type="info"
              showIcon
              message="Bot 已在线，但权限刷新超时，当前使用缓存权限；可点击右上角「刷新权限」重试。"
              style={{ marginBottom: 16 }}
            />
          ) : null}
          {renderPage()}
        </Content>
      </Layout>
    </Layout>
  );
}
