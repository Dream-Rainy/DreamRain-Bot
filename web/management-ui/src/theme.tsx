import React, { createContext, useContext, useEffect, useMemo, useState } from "react";
import { App as AntdApp, Button, ConfigProvider, Dropdown, theme as antdTheme } from "antd";
import { DesktopOutlined, MoonOutlined, SunOutlined } from "@ant-design/icons";
import zhCN from "antd/locale/zh_CN";

export type ThemeMode = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const STORAGE_KEY = "dr_manage_theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

function readStoredMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "system") {
      return raw;
    }
  } catch {
    // Ignore storage access restrictions.
  }
  return "system";
}

function readSystemDark(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia(DARK_QUERY).matches;
}

export function resolveTheme(mode: ThemeMode, systemDark: boolean): ResolvedTheme {
  if (mode === "system") return systemDark ? "dark" : "light";
  return mode;
}

export function applyThemeToDocument(mode?: ThemeMode): ResolvedTheme {
  const effectiveMode = mode ?? readStoredMode();
  const resolved = resolveTheme(effectiveMode, readSystemDark());
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.style.colorScheme = resolved;
  return resolved;
}

interface ThemeContextValue {
  mode: ThemeMode;
  resolved: ResolvedTheme;
  isDark: boolean;
  setMode: (next: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeContextValue>({
  mode: "system",
  resolved: "light",
  isDark: false,
  setMode: () => {},
});

export function useThemeMode(): ThemeContextValue {
  return useContext(ThemeContext);
}

const FONT_FAMILY =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif';

export const ThemeProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [mode, setModeState] = useState<ThemeMode>(readStoredMode);
  const [systemDark, setSystemDark] = useState<boolean>(readSystemDark);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const media = window.matchMedia(DARK_QUERY);
    const onChange = (event: MediaQueryListEvent) => setSystemDark(event.matches);
    setSystemDark(media.matches);
    if (typeof media.addEventListener === "function") {
      media.addEventListener("change", onChange);
      return () => media.removeEventListener("change", onChange);
    }
    media.addListener(onChange);
    return () => media.removeListener(onChange);
  }, []);

  const resolved = resolveTheme(mode, systemDark);
  const isDark = resolved === "dark";

  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = resolved;
    root.style.colorScheme = resolved;
  }, [resolved]);

  const setMode = (next: ThemeMode) => {
    setModeState(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // Ignore storage write restrictions.
    }
  };

  const antdConfig = useMemo(
    () =>
      isDark
        ? {
            algorithm: antdTheme.darkAlgorithm,
            token: {
              colorPrimary: "#4c7df0",
              colorInfo: "#4c7df0",
              borderRadius: 8,
              colorBgLayout: "#0b111e",
              colorBgContainer: "#121a2b",
              colorBgElevated: "#182238",
              colorBorderSecondary: "#24304a",
              fontFamily: FONT_FAMILY,
            },
            components: {
              Layout: {
                siderBg: "#0a1120",
                headerBg: "#121a2b",
                headerPadding: "0 24px",
              },
              Menu: {
                darkItemBg: "#0a1120",
                darkItemSelectedBg: "#1e3a6e",
                darkItemHoverBg: "rgba(255, 255, 255, 0.08)",
              },
              Card: {
                borderRadiusLG: 12,
              },
            },
          }
        : {
            algorithm: antdTheme.defaultAlgorithm,
            token: {
              colorPrimary: "#2b5ce6",
              colorInfo: "#2b5ce6",
              borderRadius: 8,
              colorBgLayout: "#f5f7fb",
              fontFamily: FONT_FAMILY,
            },
            components: {
              Layout: {
                siderBg: "#0f1d38",
                headerBg: "#ffffff",
                headerPadding: "0 24px",
              },
              Menu: {
                darkItemBg: "#0f1d38",
                darkItemSelectedBg: "#23427d",
                darkItemHoverBg: "rgba(255, 255, 255, 0.08)",
              },
              Card: {
                borderRadiusLG: 12,
              },
            },
          },
    [isDark],
  );

  const ctxValue = useMemo(
    () => ({ mode, resolved, isDark, setMode }),
    [mode, resolved, isDark],
  );

  return (
    <ThemeContext.Provider value={ctxValue}>
      <ConfigProvider locale={zhCN} theme={antdConfig}>
        <AntdApp>{children}</AntdApp>
      </ConfigProvider>
    </ThemeContext.Provider>
  );
};

const MODE_LABELS: Record<ThemeMode, string> = {
  system: "跟随系统",
  light: "浅色",
  dark: "深色",
};

export const ThemeModeControl: React.FC<{ compact?: boolean }> = ({ compact = false }) => {
  const { mode, isDark, setMode } = useThemeMode();
  const icon =
    mode === "system" ? (
      <DesktopOutlined />
    ) : isDark ? (
      <MoonOutlined />
    ) : (
      <SunOutlined />
    );

  return (
    <Dropdown
      trigger={["click"]}
      menu={{
        selectedKeys: [mode],
        items: [
          {
            key: "system",
            icon: <DesktopOutlined />,
            label: "跟随系统（自动）",
            onClick: () => setMode("system"),
          },
          {
            key: "light",
            icon: <SunOutlined />,
            label: "浅色模式",
            onClick: () => setMode("light"),
          },
          {
            key: "dark",
            icon: <MoonOutlined />,
            label: "深色模式",
            onClick: () => setMode("dark"),
          },
        ],
      }}
    >
      <Button
        size="small"
        icon={icon}
        aria-label={`切换主题，当前：${MODE_LABELS[mode]}`}
      >
        {compact ? "" : MODE_LABELS[mode]}
      </Button>
    </Dropdown>
  );
};
