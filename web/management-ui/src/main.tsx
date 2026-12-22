import React from "react";
import ReactDOM from "react-dom/client";
import { App as AntdApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import App from "./App";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: "#2b5ce6",
          colorInfo: "#2b5ce6",
          borderRadius: 8,
          colorBgLayout: "#f5f7fb",
          fontFamily:
            '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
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
      }}
    >
      <AntdApp>
        <App />
      </AntdApp>
    </ConfigProvider>
  </React.StrictMode>,
);
