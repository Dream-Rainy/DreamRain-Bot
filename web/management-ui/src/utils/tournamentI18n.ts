export interface LabeledOption {
  value: string;
  label: string;
  description?: string;
}

export const EVENT_STATUS_META: Record<
  string,
  { label: string; color: string; description: string }
> = {
  draft: {
    label: "草稿",
    color: "purple",
    description: "仅赛事管理员可见，筹备阶段用于编辑规则与曲库",
  },
  registration: {
    label: "报名中",
    color: "cyan",
    description: "开放选手报名与组队，尚未开始正式录分",
  },
  active: {
    label: "进行中",
    color: "success",
    description: "比赛进行中，允许按规则选游、录分并实时更新榜单",
  },
  frozen: {
    label: "已冻结",
    color: "warning",
    description: "榜单与成绩已锁定，仅管理员可复核或强改",
  },
  archived: {
    label: "已归档",
    color: "default",
    description: "赛事已完结，保留历史榜单与成绩供查阅",
  },
};

export const STAGE_STATUS_OPTIONS: LabeledOption[] = [
  { value: "pending", label: "未开始", description: "阶段尚未开放录分" },
  { value: "active", label: "进行中", description: "允许选手选游与提交成绩" },
  { value: "frozen", label: "已封榜", description: "阶段已截止，禁止普通录分" },
];

export const VISIBILITY_OPTIONS: LabeledOption[] = [
  { value: "public", label: "公开（所有群与私聊可见）" },
  { value: "groups", label: "仅指定群可见" },
];

export const ROLE_PRESET_LABELS: Record<string, string> = {
  owner: "赛事所有者（全部权限）",
  co_admin: "联合管理员（选手/录分/强改/同步）",
  referee: "裁判（选手/录分）",
  scorer: "录分员（仅录分与预览）",
  custom: "自定义权限",
};

export const TOURNAMENT_PERM_META: Record<
  string,
  { label: string; description: string }
> = {
  manage_event: {
    label: "管理赛事与规则",
    description: "修改元数据、编辑规则曲库、全量重算及分配赛内人员权限",
  },
  manage_participants: {
    label: "管理选手与队伍",
    description: "手动建档、绑定 QQ/OpenID、维护队伍与阶段选游",
  },
  submit_score: {
    label: "普通录分",
    description: "按规则配额预览与提交选手成绩",
  },
  override_score: {
    label: "强改与作废成绩",
    description: "绕过配额强制修正、锁定或作废成绩记录（写审计流水）",
  },
  sync_score: {
    label: "外置自动拉分",
    description: "预览（Dry-run）并执行外部数据源成绩同步",
  },
};

export const PARTICIPANT_STATUS_META: Record<
  string,
  { label: string; color: string }
> = {
  active: { label: "正常参赛", color: "success" },
  withdrawn: { label: "已退赛", color: "default" },
  disqualified: { label: "取消资格", color: "error" },
};

export const SCORE_LOG_ACTION_META: Record<
  string,
  { label: string; color: string }
> = {
  create: { label: "首次提交", color: "blue" },
  submit: { label: "首次提交", color: "blue" },
  update: { label: "更新成绩", color: "cyan" },
  override: { label: "管理员强改", color: "orange" },
  void: { label: "作废记录", color: "red" },
  recalculate: { label: "规则重算", color: "purple" },
  sync: { label: "自动拉分", color: "geekblue" },
};

export const PARTICIPATION_MODE_OPTIONS: LabeledOption[] = [
  {
    value: "individual",
    label: "个人赛",
    description: "选手独立参赛并按个人成绩排名",
  },
  {
    value: "team",
    label: "团队赛",
    description: "选手需加入队伍，按团队汇总规则排名",
  },
  {
    value: "hybrid",
    label: "个人 + 团队混合赛",
    description: "同时支持个人榜与团队榜（如既评个人 MVP 又评队榜）",
  },
];

export const FIELD_TYPE_OPTIONS: LabeledOption[] = [
  { value: "enum", label: "下拉枚举（如难度 Basic/Master、评级）" },
  { value: "number", label: "小数/浮点（如达成率 100.5%）" },
  { value: "integer", label: "整数（如得分 1007500 / DX分）" },
  { value: "boolean", label: "是/否开关（如是否全连 FC）" },
];

export const COMPONENT_KIND_OPTIONS: LabeledOption[] = [
  {
    value: "lookup",
    label: "查表映射（按录入选项给 pt 分）",
    description: "左列填上方枚举字段允许录入的值、右列填对应得分 pt，例如 Master→4分",
  },
  {
    value: "range_table",
    label: "分段区间（按分数档位给分）",
    description: "适合按达成率或分数划档给分，例如 ≥100.5% 给 4 分",
  },
  {
    value: "linear",
    label: "线性换算（乘系数加偏移）",
    description: "按 原值 × 系数 + 偏移量 线性转换，可选上下限截断与小数位",
  },
  {
    value: "formula",
    label: "自定义公式（数学表达式）",
    description: "支持引用前面字段与计分项，用加减乘除/min/max/round 计算",
  },
];

export const QUOTA_MODE_OPTIONS: LabeledOption[] = [
  {
    value: "unlimited",
    label: "不限次数",
    description: "选手可随时反复更新成绩，没有次数上限",
  },
  {
    value: "updates_only",
    label: "仅限制改分次数（首录不计）",
    description: "每首课题曲首次录分不占次数，之后覆盖更新才消耗配额",
  },
  {
    value: "all_submissions",
    label: "限制全部提交次数（含首录）",
    description: "首次录分和后续更新都会消耗配额",
  },
];

export const QUOTA_SCOPE_OPTIONS: LabeledOption[] = [
  {
    value: "participant_total",
    label: "全阶段合计（所有游戏共享次数）",
    description: "例如整个预选赛一共只能改分 3 次",
  },
  {
    value: "per_game",
    label: "按每个游戏独立计算",
    description: "每个游戏各自拥有独立的改分次数",
  },
  {
    value: "per_task",
    label: "按每首课题曲独立计算",
    description: "每首课题曲各自拥有独立的改分次数",
  },
];

export const AGGREGATION_MODE_OPTIONS: LabeledOption[] = [
  { value: "sum", label: "全部求和", description: "将全部有效得分直接相加" },
  {
    value: "top_n",
    label: "取最高前 N 项求和",
    description: "只计入分数最高的 N 项（需填写 N）",
  },
  {
    value: "weighted_sum",
    label: "按游戏权重加权求和",
    description: "每项得分乘以对应游戏的权重后相加",
  },
];

export const LEADERBOARD_SUBJECT_OPTIONS: LabeledOption[] = [
  { value: "participant", label: "个人榜" },
  { value: "team", label: "团队榜" },
];

export const COMPLETION_REQUIREMENT_OPTIONS: LabeledOption[] = [
  {
    value: "none",
    label: "不限制（按当前总分直接排名）",
    description: "只要有任意成绩即参与正式名次与晋级线计算",
  },
  {
    value: "all_selected_games",
    label: "所选游戏均至少传 1 分（未完赛不可晋级）",
    description: "已选满最少游戏数且每款已选游戏均至少上传 1 条成绩，未完赛者单独归入下方未完赛区",
  },
  {
    value: "all_tasks",
    label: "所选游戏全部课题曲传完（未完赛不可晋级）",
    description: "所选游戏的每一首课题曲都必须上传成绩，未传完者暂不计入正式名次与晋级名额",
  },
];

export const TEAM_AGGREGATION_OPTIONS: LabeledOption[] = [
  {
    value: "sum_member_totals",
    label: "全部队员总分相加",
    description: "把队内所有成员的阶段总分直接求和",
  },
  {
    value: "top_k_members",
    label: "取前 K 名队员总分相加",
    description: "只计入队内得分最高的 K 名成员",
  },
  {
    value: "best_per_task",
    label: "每首曲取队内最高分相加",
    description: "适合接力/互补赛制，每首课题曲只取全队最好成绩",
  },
  {
    value: "formula",
    label: "自定义团队公式",
    description: "使用 member_sum / member_avg / member_max 等变量自定义计算",
  },
];

export const SORT_ORDER_OPTIONS: LabeledOption[] = [
  { value: "desc", label: "从高到低（降序）" },
  { value: "asc", label: "从低到高（升序）" },
];

export const FORMULA_EXAMPLES = [
  { label: "两项相加", expr: "diff_pt + score_pt", desc: "难度底分 + 分数底分" },
  { label: "权重相加", expr: "diff_pt * 2 + score_pt", desc: "难度底分加倍后再加分数底分" },
  { label: "线性缩放取整", expr: "round(score * 0.1, 2)", desc: "原始分乘 0.1 保留 2 位小数" },
  { label: "保底取高", expr: "max(score_pt, 1) + diff_pt", desc: "分数底分至少算 1 分" },
  { label: "条件加成", expr: "score_pt + (2 if score >= 100.5 else 0)", desc: "达到 100.5 额外加 2 分" },
];

export const TEAM_FORMULA_VARS = [
  { key: "member_sum", desc: "全体队员总分之和" },
  { key: "member_avg", desc: "全体队员平均分" },
  { key: "member_max", desc: "队内最高个人总分" },
  { key: "best_per_task_sum", desc: "每首曲取队内最高分之和" },
  { key: "member_count", desc: "有效参赛队员人数" },
];

export const TEAM_FORMULA_EXAMPLES = [
  { label: "总分 + 最高分加成", expr: "member_sum + member_max * 0.2" },
  { label: "人均分", expr: "round(member_avg, 2)" },
  { label: "单曲最佳之和", expr: "best_per_task_sum" },
];

export const MAIMAI_RANGE_RULES = [
  { min: 100.5, min_inclusive: true, max: null, max_inclusive: true, value: 4 },
  { min: 100.0, min_inclusive: true, max: null, max_inclusive: true, value: 3 },
  { min: 99.0, min_inclusive: true, max: null, max_inclusive: true, value: 2 },
  { min: 0.0, min_inclusive: true, max: null, max_inclusive: true, value: 1 },
];

export const CHUNITHM_RANGE_RULES = [
  { min: 1007500, min_inclusive: true, max: null, max_inclusive: true, value: 4 },
  { min: 1005000, min_inclusive: true, max: null, max_inclusive: true, value: 3 },
  { min: 1000000, min_inclusive: true, max: null, max_inclusive: true, value: 2 },
  { min: 0, min_inclusive: true, max: null, max_inclusive: true, value: 1 },
];

export function makeGamePreset(
  kind: "maimai" | "chunithm" | "generic",
  index: number,
) {
  if (kind === "maimai") {
    return {
      game_id: `maimai_${index}`,
      name: index === 1 ? "舞萌 DX" : `舞萌 DX ${index}`,
      provider_game_code: "maimai",
      weight: 1.0,
      input_fields: [
        {
          key: "score",
          label: "达成率 (%)",
          field_type: "number",
          required: true,
          options: null,
          min_value: 0,
          max_value: 101,
        },
      ],
      scoring: {
        components: [
          {
            key: "score_pt",
            label: "达成率计分",
            kind: "linear",
            source_field: "score",
            mapping: null,
            rules: null,
            default: null,
            offset: 0,
            factor: 1,
            clamp_min: 0,
            clamp_max: 101,
            precision: 4,
            expression: null,
          },
        ],
        total_formula: null,
        tie_metrics: { score: "score" },
      },
    };
  }
  if (kind === "chunithm") {
    return {
      game_id: `chuni_${index}`,
      name: index === 1 ? "中二节奏" : `中二节奏 ${index}`,
      provider_game_code: "chunithm",
      weight: 1.0,
      input_fields: [
        {
          key: "score",
          label: "分数",
          field_type: "integer",
          required: true,
          options: null,
          min_value: 0,
          max_value: 1010000,
        },
      ],
      scoring: {
        components: [
          {
            key: "score_pt",
            label: "分段底分",
            kind: "range_table",
            source_field: "score",
            mapping: null,
            rules: JSON.parse(JSON.stringify(CHUNITHM_RANGE_RULES)),
            default: 0,
            offset: 0,
            factor: 1,
            clamp_min: null,
            clamp_max: null,
            precision: null,
            expression: null,
          },
        ],
        total_formula: null,
        tie_metrics: { score: "score" },
      },
    };
  }
  return {
    game_id: `g${index}`,
    name: `游戏 ${index}`,
    provider_game_code: null,
    weight: 1.0,
    input_fields: [
      {
        key: "difficulty",
        label: "难度",
        field_type: "enum",
        required: true,
        options: ["1", "2", "3", "4"],
        min_value: null,
        max_value: null,
      },
      {
        key: "score",
        label: "分数",
        field_type: "number",
        required: true,
        options: null,
        min_value: 0,
        max_value: 101,
      },
    ],
    scoring: {
      components: [
        {
          key: "diff_pt",
          label: "难度底分",
          kind: "lookup",
          source_field: "difficulty",
          mapping: { "1": 1, "2": 2, "3": 3, "4": 4 },
          rules: null,
          default: null,
          offset: 0,
          factor: 1,
          clamp_min: null,
          clamp_max: null,
          precision: null,
          expression: null,
        },
        {
          key: "score_pt",
          label: "分数底分",
          kind: "range_table",
          source_field: "score",
          mapping: null,
          rules: JSON.parse(JSON.stringify(MAIMAI_RANGE_RULES)),
          default: null,
          offset: 0,
          factor: 1,
          clamp_min: null,
          clamp_max: null,
          precision: null,
          expression: null,
        },
      ],
      total_formula: null,
      tie_metrics: { score: "score" },
    },
  };
}

export const RULE_TEMPLATES: {
  id: string;
  label: string;
  description: string;
  spec: any;
}[] = [
  {
    id: "eight_pick_three",
    label: "8 选 3 综合音游预选赛",
    description: "8 款游戏任选 3 款，每款 3 首课题曲，难度+分数底分制，最多改分 3 次",
    spec: {
      schema_version: 1,
      participation: {
        mode: "individual",
        team_min_size: 1,
        team_max_size: 4,
        self_register: true,
        self_team_manage: true,
      },
      games: Array.from({ length: 8 }, (_, index) => makeGamePreset("generic", index + 1)),
      tracks: [{ track_id: "default", name: "默认赛道", allowed_game_ids: null }],
      stages: [
        {
          stage_id: "qual",
          name: "预选赛",
          order: 1,
          status: "active",
          start_time: null,
          end_time: null,
          game_selection: {
            min_games: 3,
            max_games: 3,
            allow_change_after_submit: false,
            duplicate_games_allowed: false,
          },
          submission_policy: {
            quota_mode: "updates_only",
            quota_scope: "participant_total",
            max_count: 3,
            require_higher_score: false,
          },
          track_pools: {
            default: Object.fromEntries(
              Array.from({ length: 8 }, (_, index) => [
                `g${index + 1}`,
                [
                  { task_id: "t1", title: `游戏 ${index + 1} 课题曲 1`, subtitle: null, jacket_url: null },
                  { task_id: "t2", title: `游戏 ${index + 1} 课题曲 2`, subtitle: null, jacket_url: null },
                  { task_id: "t3", title: `游戏 ${index + 1} 课题曲 3`, subtitle: null, jacket_url: null },
                ],
              ]),
            ),
          },
          task_aggregation: { mode: "sum", top_n: null },
          game_aggregation: { mode: "sum", top_n: null },
          sync_policies: {},
        },
      ],
      leaderboards: [
        {
          leaderboard_id: "individual",
          title: "个人总榜",
          subject: "participant",
          stage_ids: ["qual"],
          track_id: null,
          team_aggregation: null,
          sort_keys: [
            { field: "total_points", order: "desc" },
            { field: "tie_sum.score", order: "desc" },
          ],
          cutoff: { rank: 16, label: "晋级正赛线" },
        },
      ],
    },
  },
  {
    id: "single_maimai",
    label: "单游戏个人积分赛（舞萌 DX）",
    description: "单游戏 3 首课题曲，直接累加达成率，不限改分次数，仅保留更高分",
    spec: {
      schema_version: 1,
      participation: {
        mode: "individual",
        team_min_size: 1,
        team_max_size: 4,
        self_register: true,
        self_team_manage: true,
      },
      games: [makeGamePreset("maimai", 1)],
      tracks: [{ track_id: "default", name: "公开组", allowed_game_ids: null }],
      stages: [
        {
          stage_id: "qual",
          name: "海选赛",
          order: 1,
          status: "active",
          start_time: null,
          end_time: null,
          game_selection: {
            min_games: 1,
            max_games: 1,
            allow_change_after_submit: false,
            duplicate_games_allowed: false,
          },
          submission_policy: {
            quota_mode: "unlimited",
            quota_scope: "participant_total",
            max_count: null,
            require_higher_score: true,
          },
          track_pools: {
            default: {
              maimai_1: [
                { task_id: "t1", title: "课题曲 1", subtitle: "MASTER", jacket_url: null },
                { task_id: "t2", title: "课题曲 2", subtitle: "MASTER", jacket_url: null },
                { task_id: "t3", title: "课题曲 3", subtitle: "MASTER", jacket_url: null },
              ],
            },
          },
          task_aggregation: { mode: "sum", top_n: null },
          game_aggregation: { mode: "sum", top_n: null },
          sync_policies: {},
        },
      ],
      leaderboards: [
        {
          leaderboard_id: "individual",
          title: "个人总榜",
          subject: "participant",
          stage_ids: ["qual"],
          track_id: null,
          team_aggregation: null,
          sort_keys: [{ field: "total_points", order: "desc" }],
          cutoff: { rank: 8, label: "八强晋级线" },
        },
      ],
    },
  },
  {
    id: "team_hybrid",
    label: "团队接力 + 个人双榜赛",
    description: "2~3 人组队，同时统计个人总榜与团队榜（每曲取队内最高分）",
    spec: {
      schema_version: 1,
      participation: {
        mode: "hybrid",
        team_min_size: 2,
        team_max_size: 3,
        self_register: true,
        self_team_manage: true,
      },
      games: [makeGamePreset("maimai", 1), makeGamePreset("chunithm", 1)],
      tracks: [{ track_id: "default", name: "默认赛道", allowed_game_ids: null }],
      stages: [
        {
          stage_id: "main",
          name: "正赛阶段",
          order: 1,
          status: "active",
          start_time: null,
          end_time: null,
          game_selection: {
            min_games: 1,
            max_games: 2,
            allow_change_after_submit: false,
            duplicate_games_allowed: false,
          },
          submission_policy: {
            quota_mode: "unlimited",
            quota_scope: "participant_total",
            max_count: null,
            require_higher_score: true,
          },
          track_pools: {
            default: {
              maimai_1: [
                { task_id: "m1", title: "舞萌课题曲 1", subtitle: null, jacket_url: null },
                { task_id: "m2", title: "舞萌课题曲 2", subtitle: null, jacket_url: null },
              ],
              chuni_1: [
                { task_id: "c1", title: "中二课题曲 1", subtitle: null, jacket_url: null },
                { task_id: "c2", title: "中二课题曲 2", subtitle: null, jacket_url: null },
              ],
            },
          },
          task_aggregation: { mode: "sum", top_n: null },
          game_aggregation: { mode: "sum", top_n: null },
          sync_policies: {},
        },
      ],
      leaderboards: [
        {
          leaderboard_id: "team",
          title: "团队总榜",
          subject: "team",
          stage_ids: ["main"],
          track_id: null,
          team_aggregation: { mode: "best_per_task", top_k: null, formula: null },
          sort_keys: [{ field: "total_points", order: "desc" }],
          cutoff: { rank: 4, label: "四强线" },
        },
        {
          leaderboard_id: "individual",
          title: "个人 MVP 榜",
          subject: "participant",
          stage_ids: ["main"],
          track_id: null,
          team_aggregation: null,
          sort_keys: [{ field: "total_points", order: "desc" }],
          cutoff: null,
        },
      ],
    },
  },
];
