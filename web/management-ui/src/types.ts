export type ModuleId =
  | "account"
  | "selfservice"
  | "clanbattle"
  | "aliases"
  | "tournament"
  | "permissions"
  | "ops";

export interface WebUserInfo {
  id: string;
  username: string;
  display_name?: string | null;
}

export interface IdentityBindingInfo {
  subject_uuid: string;
  primary_adapter?: string | null;
  bot_id?: string | null;
  platform_id?: string | null;
  legacy_qq?: string | null;
  external_label?: string | null;
  bound_at?: string | null;
}

export interface GroupEntry {
  id: string;
  label?: string;
  name?: string;
  clan_name?: string;
  adapter?: "onebot" | "qq" | string;
  group_openid?: string;
  legacy_group?: string;
  editable?: boolean;
}

export interface Profile {
  user: WebUserInfo;
  bound: boolean;
  binding?: IdentityBindingInfo | null;
  admin: boolean;
  blocked?: boolean;
  modules: string[];
  capabilities: string[];
  groups?: GroupEntry[];
  clanbattle_groups?: GroupEntry[];
  bot_online: boolean;
  permissions_stale?: boolean;
}

export interface BindCandidate {
  adapter?: string | null;
  display_name?: string | null;
  external_label?: string | null;
  legacy_qq?: string | null;
  subject_uuid?: string | null;
}

export interface BindStatusResponse {
  code?: string | null;
  status?: "pending" | "bot_verified" | "consumed" | "rejected" | "expired" | "none";
  expires_in?: number;
  candidate?: BindCandidate | null;
}

export const MODULE_META: Record<
  ModuleId,
  { title: string; path: string; description: string }
> = {
  account: {
    title: "账号中心",
    path: "/manage/account/",
    description: "管理登录密码与 QQ / OpenID 身份绑定",
  },
  selfservice: {
    title: "个人工具",
    path: "/manage/selfservice/",
    description: "舞萌/中二 LXNS、公主连结会战与极验验证、OpenID 认领与群聊按钮绑定",
  },
  clanbattle: {
    title: "公会战指挥台",
    path: "/manage/clanbattle/",
    description: "查看出刀进度、伤害分布、成员登记与出刀修正",
  },
  aliases: {
    title: "别名审批",
    path: "/manage/aliases/",
    description: "检索曲库、提交别名申请、审核队列与作品映射",
  },
  tournament: {
    title: "赛事管理",
    path: "/manage/tournament/",
    description: "维护多游戏赛事、规则配置、选手录分与榜单",
  },
  permissions: {
    title: "权限管理",
    path: "/manage/permissions/",
    description: "全局能力授权、插件开关、黑白名单与 Web 账号管理",
  },
  ops: {
    title: "运维中心",
    path: "/manage/ops/",
    description: "超管专用：OpenID 路由审批、曲库/缓存/花名册维护、会战与竞技场运维",
  },
};
