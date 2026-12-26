export type CoverProject = { id: string; name: string; created_at: string };

const illustrations = [
  { theme: "robot", palette: "teal", keywords: "机械臂 机器人 协作臂 机械手 工业自动化 智能制造 自动化生产线 机械加工 末端执行器 robot" },
  { theme: "satellite", palette: "blue", keywords: "卫星通信 北斗 低轨卫星 卫星 星座 通信 天线 通讯 5G 6G 信号传输 无线网络 satellite" },
  { theme: "battery", palette: "teal", keywords: "固态电池 锂电池 储能 锂离子电池 动力电池 电池 电芯 锂电 电解液 钠离子 超级电容 battery" },
  { theme: "biotech", palette: "violet", keywords: "基因 生物制药 核酸 生物医药 抗体 蛋白质 生物技术 生物工程 疫苗 药物 医药 制药 DNA RNA biotech" },
  { theme: "solar", palette: "gold", keywords: "光伏 太阳能 钙钛矿 光伏电池 太阳电池 光伏组件 太阳能电池 TOPCon solar photovoltaic" },
  { theme: "medical", palette: "aqua", keywords: "医疗影像 磁共振 医疗器械 医学影像 医疗设备 医疗 医用 超声诊断 手术 医学 诊断仪 MRI medical" },
  { theme: "ev", palette: "teal", keywords: "新能源汽车 充电桩 电动汽车 新能源车 电动汽车充电 智能驾驶 自动驾驶 智能网联 车联网 车载 汽车 充电设施 无人驾驶 电动车 electric_vehicle EV" },
  { theme: "compute", palette: "blue", keywords: "人工智能 大模型 数据中心 神经网络 机器学习 深度学习 云计算 算力 服务器 边缘计算 自然语言处理 生成式智能 算法 数据挖掘 大数据 软件 AI GPT LLM" },
  { theme: "rail", palette: "blue", keywords: "高铁 轨道交通 动车 列车 地铁 铁路 铁道 轨道运输 磁悬浮 railway" },
  { theme: "hydrogen", palette: "sky", keywords: "氢能 燃料电池 储氢 制氢 氢燃料 加氢站 电解水 氢气 氢电解 hydrogen" },
  { theme: "chemical", palette: "peach", keywords: "石油化工 精馏 化工 催化剂 反应釜 石油 炼化 催化 化学工程 天然气 炼油 化学合成 petrochemical" },
  { theme: "drone", palette: "aqua", keywords: "无人机 旋翼 低空 飞行器 多旋翼 无人飞行 航拍 无人航空 eVTOL drone UAV" },
  { theme: "material", palette: "violet", keywords: "石墨烯 复合材料 新材料 纳米材料 高分子 陶瓷 碳纤维 合金 金属材料 先进材料 材料 graphene" },
  { theme: "farm", palette: "sage", keywords: "智慧农业 农业 农作物 灌溉 作物 农机 育种 种植 温室 水稻 牧业 植物工厂 农田 agriculture" },
  { theme: "printer", palette: "peach", keywords: "3D打印 增材制造 三维打印 金属打印 光固化 熔融沉积 3D_printing" },
  { theme: "rocket", palette: "violet", keywords: "火箭 航天 推进器 航空 飞机 航天器 飞行控制 运载器 发动机 飞行推进 aerospace rocket" },
  { theme: "water", palette: "aqua", keywords: "水处理 净水 过滤膜 污水 废水 环保 环境治理 海水淡化 水质 环境保护 除污 反渗透 净化 water_treatment" },
  { theme: "building", palette: "sky", keywords: "智慧建筑 建筑 楼宇 装配式建筑 绿色建筑 建造 建材 土木 施工 混凝土 桥梁 工程结构 智慧城市 BIM" },
  { theme: "grid", palette: "violet", keywords: "智能电网 输电 变压器 配电 电网 电力 电气工程 特高压 变电站 智能电表 power_grid" },
  { theme: "ship", palette: "sky", keywords: "船舶 货轮 海洋工程 造船 海工 轮船 船体 航运 海运 码头 集装箱船 潜水器 ship" },
  { theme: "optics", palette: "teal", keywords: "视觉识别 光学 镜头 机器视觉 视觉 图像 相机 摄像头 摄像机 识别 成像 激光 光电 摄影 图像处理 光学系统 vision camera optics" },
  { theme: "circuit", palette: "blue", keywords: "半导体 晶圆 芯片 集成电路 处理器 光刻机 光刻 封装 晶体管 FPGA GPU CPU chip wafer semiconductor" },
  { theme: "turbine", palette: "gold", keywords: "风力发电 风电 风机 风能 风力 风场 能源 新能源 可再生能源 wind_turbine 发电 wind" },
] as const;

type Illustration = (typeof illustrations)[number];
export type ProjectCover = { art: Illustration; tone: number };

const normalize = (text: string) => text.normalize("NFKC").toLowerCase().replace(/[\s·_-]/g, "");
const generic = new Set("能源 新能源 识别 材料 算法 软件 图像 成像 视觉 医疗 智能制造 AI 发动机 通信 发电 wind".split(" "));
const specific = new Set("芯片 晶圆 半导体 集成电路 光伏电池 太阳能电池 燃料电池 动力电池 锂离子电池 固态电池 医疗影像 医学影像 风力发电 卫星通信 无人机 3D打印 增材制造".split(" "));

// Prefer specific technologies over generic terms. Keep the catalogue order for equal scores.
const rules = illustrations.flatMap(art => art.keywords.split(" ").map(word => {
  const term = normalize(word);
  const boundary = /^[a-z0-9]{1,3}$/.test(term) || term === "wind"
    ? new RegExp(`(^|[^a-z0-9])${term}(?![a-z0-9])`) : null;
  const weight = specific.has(word) ? 10 : generic.has(word) ? 1 : Math.min(8, term.length + 2);
  return { art, term, boundary, weight };
})).sort((a, b) => b.weight - a.weight);

export function matchIndustry(name: string) {
  const raw = name.normalize("NFKC").toLowerCase();
  const text = normalize(name);
  return rules.find(({ term, boundary }) => boundary ? boundary.test(raw) : text.includes(term))?.art;
}

function projectHash(id: string) {
  let hash = 2166136261;
  for (const char of id) hash = Math.imul(hash ^ char.codePointAt(0)!, 16777619);
  return hash >>> 0;
}

export function singleProjectCover(id: string, name: string): ProjectCover {
  return { art: matchIndustry(name) ?? illustrations[projectHash(id) % illustrations.length], tone: 0 };
}

// Allocate against the directory before applying the home-page limit or project search.
export function allocateProjectCovers(projects: readonly CoverProject[]) {
  const covers = new Map<string, ProjectCover>();
  const usage = new Map<Illustration, number>();
  const previous: Illustration[] = [];
  let remaining = new Set<Illustration>(illustrations);
  const ordered = [...projects].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
  for (const project of ordered) {
    let art = matchIndustry(project.name);
    if (!art) {
      // Use each illustration once per fallback round, avoiding the last two cards when possible.
      if (!remaining.size) remaining = new Set(illustrations);
      const available = [...remaining].filter(item => !previous.includes(item));
      const pool = available.length ? available : [...remaining];
      const minimum = Math.min(...pool.map(item => usage.get(item) ?? 0));
      const choices = pool.filter(item => (usage.get(item) ?? 0) === minimum);
      art = choices[projectHash(project.id) % choices.length];
      remaining.delete(art);
    }
    const count = usage.get(art) ?? 0;
    covers.set(project.id, { art, tone: [0, 22, -24][count % 3] });
    usage.set(art, count + 1);
    if (previous.length === 2) previous.shift();
    previous.push(art);
  }
  return covers;
}
