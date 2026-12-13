/**
 * Which vendored brand mark (public/logos/<stem>.svg, listed with source + licence in public/logos/manifest.json)
 * stands for a product. One map for the whole product; BrandLogo draws it. Pure data + resolvers (no React).
 *
 * Keys: AI = the AI catalogue key (backend ai_inventory/catalogue.py) or a model-connection provider key
 * (ai_models/adapters.py PROVIDERS); software = the software-agent LIB key (routers/software_agents_router.py),
 * then the AI catalogue key; OS = a regex over the OS family / name; cloud = the provider. Anything else gets the
 * scanned icon (iconSrc) or the lettermark. Marks are same-origin files: no icon CDN, so no request reveals which
 * apps a tenant runs.
 */

export type BrandKind = 'ai' | 'os' | 'software' | 'cloud' | 'model';
/** A category glyph for AI entries that are not one brand (a GPU, model files, an unbranded library). */
export type GenericIcon = 'gpu' | 'models' | 'extension' | 'library' | 'api';

export const LOGO_DIR = '/logos/';

/** AI catalogue key (2026.12.3), model-connection provider key, AI usage source key or AI network service key (net-*) → file stem. */
export const AI_LOGOS: Readonly<Record<string, string>> = {
  // runtimes, apps, coding tools
  ollama: 'ollama', lmstudio: 'lmstudio', vllm: 'vllm', 'open-webui': 'open-webui', comfyui: 'comfyui',
  claude: 'claude', chatgpt: 'openai', copilot: 'copilot', cursor: 'cursor', windsurf: 'windsurf', codeium: 'windsurf',
  'claude-code': 'claude-code', 'github-copilot': 'github-copilot', cline: 'cline', 'roo-code': 'roo-code',
  'amazon-q': 'aws', 'gemini-code-assist': 'gemini',
  // cloud AI services and platforms
  gemini: 'gemini', perplexity: 'perplexity', mistral: 'mistral', deepseek: 'deepseek', huggingface: 'huggingface',
  'azure_openai.deployment': 'azure-ai', 'azure_openai.assistant': 'azure-ai', 'aws.bedrock.model': 'bedrock',
  'aws.bedrock.agent': 'bedrock', 'aws.sagemaker.endpoint': 'aws', 'gcp.vertex.endpoint': 'vertex-ai', 'gcp.vertex.model': 'vertex-ai',
  'mcp-config': 'mcp',
  localai: 'localai', 'llama-cpp': 'llama-cpp', anythingllm: 'anythingllm', gpt4all: 'gpt4all', jan: 'jan', continue: 'continue',
  tabnine: 'tabnine', cody: 'cody',
  // SDKs and libraries: the brand of the project or of the service they call
  'py-openai': 'openai', 'py-anthropic': 'anthropic', 'py-transformers': 'huggingface', 'py-torch': 'pytorch',
  'py-tensorflow': 'tensorflow', 'py-langchain': 'langchain', 'py-langgraph': 'langchain', 'py-llama-index': 'llamaindex', 'py-ollama': 'ollama',
  'py-huggingface-hub': 'huggingface', 'py-diffusers': 'huggingface', 'py-google-generativeai': 'gemini',
  'py-google-genai': 'gemini', 'py-mistralai': 'mistral', 'py-cohere': 'cohere', 'py-crewai': 'crewai',
  'py-pyautogen': 'microsoft', 'py-mcp': 'mcp', 'py-llama-cpp-python': 'llama-cpp', 'py-sentence-transformers': 'huggingface',
  'js-openai': 'openai', 'js-anthropic-ai-sdk': 'anthropic', 'js-google-generative-ai': 'gemini', 'js-google-genai': 'gemini',
  'js-mistralai-mistralai': 'mistral', 'js-cohere-ai': 'cohere', 'js-langchain': 'langchain', 'js-llamaindex': 'llamaindex',
  'js-ai': 'vercel', 'js-huggingface-inference': 'huggingface', 'js-huggingface-transformers': 'huggingface',
  'js-xenova-transformers': 'huggingface', 'js-ollama': 'ollama', 'js-modelcontextprotocol-sdk': 'mcp',
  'js-tensorflow-tfjs': 'tensorflow', 'js-onnxruntime-node': 'onnx', 'js-replicate': 'replicate', 'js-groq-sdk': 'groq',
  'go-sashabaranov-go-openai': 'openai', 'go-openai-openai-go': 'openai', 'go-anthropics-anthropic-sdk-go': 'anthropic',
  'go-google-generative-ai-go': 'gemini', 'go-genai': 'gemini', 'go-tmc-langchaingo': 'langchain', 'go-ollama-ollama': 'ollama',
  'go-mark3labs-mcp-go': 'mcp', 'go-modelcontextprotocol-go-sdk': 'mcp',
  // model-connection providers (Administration → AI model connections)
  openai: 'openai', azure_openai: 'azure-ai', anthropic: 'anthropic', xai: 'xai', huggingface_tgi: 'huggingface',
  // vendors as the AI catalogue names them (AI Overview "By provider")
  anysphere: 'cursor', github: 'github-copilot', google: 'gemini', alphabet: 'gemini', amazon: 'aws', aws: 'aws',
  microsoft: 'microsoft', 'mistral ai': 'mistral', 'hugging face': 'huggingface', 'perplexity ai': 'perplexity',
  'vllm project': 'vllm', 'open webui': 'open-webui', 'comfy org': 'comfyui', 'element labs': 'lmstudio', 'roo code': 'roo-code',
  'nomic ai': 'gpt4all', sourcegraph: 'cody', 'mintplex labs': 'anythingllm', 'jan (menlo research)': 'jan',
  'ggml.ai': 'llama-cpp',
  // AI usage sources: programs whose local chat history CAIVA reads (ai_observability local_usage.py + readers_*.py)
  codex: 'openai', 'chatgpt-desktop': 'openai', 'claude-desktop-mcp': 'claude', 'claude-cowork': 'claude',
  'vscode-copilot-chat': 'github-copilot', 'copilot-cli': 'github-copilot', 'gemini-cli': 'gemini', 'gemini-cli-legacy': 'gemini',
  'qwen-code': 'qwen', kiro: 'kiro', 'kiro-cli': 'kiro', aider: 'aider', 'cursor-agent': 'cursor', 'kilo-code': 'kilo-code',
  'kilo-code-tasks': 'kilo-code', 'vscode-ext-chats': 'vscode', trae: 'si/trae', 'trae-cli': 'si/trae', 'tabnine-cli': 'tabnine',
  'tabnine-cli-legacy': 'tabnine', 'tabnine-agent': 'tabnine', 'auggie-cli': 'augment', junie: 'junie',
  'jetbrains-ai-assistant': 'si/jetbrains', opencode: 'si/opencode', goose: 'goose', zed: 'si/zedindustries',
  'windsurf-transcripts': 'windsurf', 'open-interpreter': 'open-interpreter', msty: 'msty', 'cherry-studio': 'cherry-studio',
  warp: 'si/warp',
  // AI network services (AI network watch): net-<service>
  'net-openai': 'openai', 'net-anthropic': 'anthropic', 'net-copilot': 'copilot', 'net-github-copilot': 'github-copilot',
  'net-gemini': 'gemini', 'net-perplexity': 'perplexity', 'net-mistral': 'mistral', 'net-deepseek': 'deepseek', 'net-xai': 'xai',
  'net-grok': 'xai', 'net-huggingface': 'huggingface', 'net-cursor': 'cursor', 'net-windsurf': 'windsurf', 'net-codeium': 'windsurf',
  'net-poe': 'si/poe', 'net-characterai': 'characterai', 'net-meta': 'meta', 'net-groq': 'groq', 'net-together': 'together',
  'net-openrouter': 'si/openrouter',
};

/** AI catalogue keys with no brand of their own: a category glyph, never a made-up mark. */
const AI_GENERIC: Readonly<Record<string, GenericIcon>> = {
  gpu: 'gpu', 'model-files': 'models', 'browser-ai-assistant': 'extension', openai_compatible: 'api',
};
const GENERIC_CATEGORY: Readonly<Record<string, GenericIcon>> = {
  gpu: 'gpu', model_file: 'models', browser_extension: 'extension',
  python_library: 'library', js_library: 'library', go_library: 'library',
};

/** Software-agent LIB key → file stem (Microsoft products without a mark of their own show Microsoft's). */
export const SOFTWARE_LOGOS: Readonly<Record<string, string>> = {
  windows: 'windows', linux: 'linux', macos: 'apple', postgresql: 'postgresql', mysql: 'mysql', mariadb: 'mariadb',
  mssql: 'mssql', oracle: 'oracle', db2: 'ibm', apache: 'apache', nginx: 'nginx', iis: 'microsoft', websphere: 'ibm',
  safari: 'safari', sharepoint: 'microsoft', chrome: 'chrome', edge: 'microsoft', firefox: 'firefox', whatsapp: 'whatsapp',
  teams: 'microsoft', slack: 'slack', zoom: 'zoom', skype: 'microsoft', claude: 'claude', chatgpt: 'openai', copilot: 'copilot',
  msoffice: 'microsoft', libreoffice: 'libreoffice', acrobat: 'adobe', anydesk: 'anydesk', teamviewer: 'teamviewer',
  rdp: 'microsoft', forticlient: 'fortinet', openvpn: 'openvpn', anyconnect: 'cisco', wireguard: 'wireguard',
  defender: 'microsoft', keepass: 'keepassxc', bitwarden: 'bitwarden', onepassword: '1password', vscode: 'vscode', git: 'git',
  java: 'java', dotnet: 'dotnet', python: 'python', nodejs: 'nodejs', mongodb: 'mongodb', redis: 'redis',
  elasticsearch: 'elasticsearch', cassandra: 'cassandra', tomcat: 'tomcat', exchange: 'microsoft', activedirectory: 'microsoft',
  docker: 'docker', kubernetes: 'kubernetes', vmware: 'vmware', hyperv: 'microsoft', virtualbox: 'virtualbox',
  rabbitmq: 'rabbitmq', kafka: 'kafka', datadog: 'datadog', veeam: 'veeam', filezilla: 'filezilla',
};

/** OS family / name / normalised key, first match wins (network OSes before "ios", distros before plain Linux). */
export const OS_RULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/windows/, 'windows'],
  [/cisco|ios[ -]?xe|ios[ -]?xr|nx-?os/, 'cisco'],
  [/forti(os|gate|net)/, 'fortinet'],
  [/pan-?os|palo ?alto/, 'paloaltonetworks'],
  [/esxi|vmware/, 'vmware'],
  [/android/, 'android'],
  [/mac ?os|os ?x\b|darwin|\b(ios|ipados|iphone|ipad)\b/, 'apple'],
  [/ubuntu/, 'ubuntu'],
  [/debian/, 'debian'],
  [/red ?hat|\brhel/, 'redhat'],
  [/centos/, 'centos'],
  [/fedora/, 'fedora'],
  [/rocky/, 'rockylinux'],
  [/alma/, 'almalinux'],
  [/opensuse/, 'opensuse'],
  [/suse|\bsles/, 'suse'],
  [/arch ?linux|^arch\b/, 'archlinux'],
  [/alpine/, 'alpinelinux'],
  [/kali/, 'kalilinux'],
  [/linux ?mint|\bmint\b/, 'linuxmint'],
  [/amazon ?linux|\bamzn/, 'aws'],
  [/oracle ?linux/, 'oracle'],
  [/freebsd/, 'freebsd'],
  [/linux/, 'linux'],
];

/** A model's name → the family's maker (Ollama tags, Hugging Face ids, cloud model ids). */
export const MODEL_RULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/claude/, 'claude'],
  [/(^|[^a-z])(gpt|o[134])([^a-z]|$)|chatgpt|davinci|text-embedding|dall-?e|whisper/, 'openai'],
  [/gemini/, 'gemini'],
  [/gemma/, 'gemma'],
  [/(^|[^a-z])(code)?llama/, 'meta'],
  [/mi[sx]tral|codestral|pixtral|magistral|devstral/, 'mistral'],
  [/qwen|qwq/, 'qwen'],
  [/deepseek/, 'deepseek'],
  [/(^|[^a-z])phi-?\d/, 'microsoft'],
  [/grok/, 'xai'],
  [/command-|(^|[^a-z])aya/, 'cohere'],
  [/granite/, 'ibm'],
  [/nemotron/, 'nvidia'],
];

/** A program's display name (as the host's installed list names it) → file stem, first match wins; anything else gets
 *  its own scanned icon or the lettermark. */
export const SOFTWARE_NAME_RULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/claude code/, 'claude-code'], [/^claude\b/, 'claude'], [/chatgpt|openai/, 'openai'], [/github copilot/, 'github-copilot'], [/copilot/, 'copilot'],
  [/ollama/, 'ollama'], [/lm ?studio/, 'lmstudio'], [/^cursor\b/, 'cursor'], [/windsurf/, 'windsurf'],
  [/visual studio code|\bvs ?code\b/, 'vscode'], [/google chrome|chromium|chrome remote desktop/, 'chrome'], [/firefox/, 'firefox'], [/safari/, 'safari'],
  [/postgres/, 'postgresql'], [/mariadb/, 'mariadb'], [/mysql/, 'mysql'], [/sql server/, 'mssql'], [/\bredis\b/, 'redis'], [/mongodb/, 'mongodb'],
  [/elasticsearch/, 'elasticsearch'], [/cassandra/, 'cassandra'], [/rabbitmq/, 'rabbitmq'], [/kafka/, 'kafka'],
  [/node\.?js/, 'nodejs'], [/^python\b|\bpython \d/, 'python'], [/\bjava\b|\bjdk\b|\bjre\b|temurin|openjdk/, 'java'], [/\.net\b|dotnet/, 'dotnet'],
  [/^git\b(?!hub)/, 'git'], [/docker/, 'docker'], [/kubernetes|kubectl/, 'kubernetes'], [/virtualbox/, 'virtualbox'], [/vmware/, 'vmware'],
  [/\bzoom\b/, 'zoom'], [/\bslack\b/, 'slack'], [/whatsapp/, 'whatsapp'], [/teamviewer/, 'teamviewer'], [/anydesk/, 'anydesk'],
  [/libreoffice/, 'libreoffice'], [/adobe|acrobat/, 'adobe'], [/filezilla/, 'filezilla'], [/openvpn/, 'openvpn'], [/wireguard/, 'wireguard'],
  [/forti/, 'fortinet'], [/cisco|anyconnect/, 'cisco'], [/keepass/, 'keepassxc'], [/bitwarden/, 'bitwarden'], [/1password/, '1password'],
  [/tomcat/, 'tomcat'], [/nginx/, 'nginx'], [/\bapache\b/, 'apache'], [/veeam/, 'veeam'], [/nvidia/, 'nvidia'], [/oracle/, 'oracle'],
  [/^aws\b|amazon web services/, 'aws'], [/pgadmin/, 'postgresql'], [/^visual studio\b/, 'microsoft'],
  [/\bmicrosoft\b|^windows\b|^(security )?update for .*windows/, 'microsoft'],   // 'Security Update for Microsoft Office', Windows updates
];

const CLOUD_RULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/azure|microsoft/, 'azure'],
  [/aws|amazon/, 'aws'],
  [/gcp|google/, 'google-cloud'],
];

const firstMatch = (rules: ReadonlyArray<readonly [RegExp, string]>, s: string) => rules.find(([re]) => re.test(s))?.[1] ?? null;
const low = (...parts: (string | null | undefined)[]) => parts.filter(Boolean).join(' ').toLowerCase();

/** The vendored file for a product, or null (then the scanned icon or the lettermark). */
export function brandLogoFile(kind: BrandKind, id?: string | null, name?: string | null): string | null {
  const key = (id || '').trim().toLowerCase();
  let stem: string | null = null;
  if (kind === 'ai') stem = AI_LOGOS[key] ?? null;
  else if (kind === 'software') stem = SOFTWARE_LOGOS[key] ?? AI_LOGOS[key] ?? firstMatch(SOFTWARE_NAME_RULES, low(name));
  else if (kind === 'os') stem = firstMatch(OS_RULES, low(id, name));
  else if (kind === 'cloud') stem = firstMatch(CLOUD_RULES, low(id, name));
  else if (kind === 'model') stem = firstMatch(MODEL_RULES, low(id, name));
  return stem ? `${LOGO_DIR}${stem}.svg` : null;
}

/** The category glyph for an unbranded AI entry (by key, else by its catalogue category), or null. */
export function genericAiIcon(id?: string | null, category?: string | null): GenericIcon | null {
  const key = (id || '').trim().toLowerCase();
  if (AI_LOGOS[key]) return null;
  return AI_GENERIC[key] ?? GENERIC_CATEGORY[category || ''] ?? null;
}

/** The publisher's mark by the same rules ("Microsoft Corporation", "Oracle America"), or null. */
export function publisherLogoFile(publisher?: string | null): string | null {
  const stem = firstMatch(SOFTWARE_NAME_RULES, low(publisher));
  return stem ? `${LOGO_DIR}${stem}.svg` : null;
}

/**
 * Simple Icons (CC0, simple-icons@16.40.0): every mark in public/logos/si/<slug>.svg (brand colour filled in) and
 * public/logos/si/index.json, normalised title/alias -> slug, built by scripts/build-si-logos.py, which leaves out
 * titles that are ordinary words in program names ("Update", "Studio", ...). Used for software no rule above names.
 */
export const SI_DIR = '/logos/si/';
const CORP = /\b(inc|incorporated|corporation|corp|ltd|limited|llc|gmbh|ag|sa|s a|co|company|bv|b v|oy|ab|plc|pty|srl|spa|kg|software|technologies|technology|systems|labs|team|foundation|project|contributors|developers)\b/g;
/** Same normalisation as scripts/build-si-logos.py `norm` (the index keys). */
export const productKey = (s?: string | null) => (s || '').toLowerCase().replace(/\(.*?\)/g, ' ')
  .replace(/\b(v?\d[\w.]*|x64|x86|amd64|arm64|64-bit|32-bit|64 bit|32 bit)\b/g, ' ')
  .replace(/[^a-z0-9+#]+/g, ' ').replace(/\s+/g, ' ').trim();
/** The first 4, 3, 2 and 1 words. */
const leading = (text: string) => {
  const w = text.split(' ').filter(Boolean);
  return Array.from({ length: Math.min(4, w.length) }, (_, i) => w.slice(0, Math.min(4, w.length) - i).join(' '));
};
/** The Simple Icons file for a program: its name's leading words, then "... by <vendor>", then its publisher. */
export function siLogoFile(index: Readonly<Record<string, string>> | null, name?: string | null, publisher?: string | null): string | null {
  if (!index) return null;
  const n = productKey(name);
  const by = n.match(/\b(?:by|from) (.+)$/)?.[1];
  const pub = productKey(publisher).replace(CORP, ' ').replace(/\s+/g, ' ').trim();
  for (const c of [...leading(n), ...(by ? leading(by) : []), ...leading(pub)]) if (index[c]) return `${SI_DIR}${index[c]}.svg`;
  return null;
}

const PNG_DATA_URL = 'data:image/png;base64,';
/** 256 KiB of base64: far above a 32 px PNG; anything bigger is not an icon. */
const MAX_ICON_CHARS = 256 * 1024;
/** A scanned program icon is used only as an inline PNG data URL with clean base64; anything else is ignored. */
export function safeIconSrc(src?: string | null): string | null {
  if (typeof src !== 'string' || !src.startsWith(PNG_DATA_URL) || src.length > MAX_ICON_CHARS) return null;
  const b64 = src.slice(PNG_DATA_URL.length);
  return b64.length > 0 && b64.length % 4 === 0 && /^[A-Za-z0-9+/]+={0,2}$/.test(b64) ? src : null;
}

/** The register rows' letter: the first letter or digit of the name, upper-case. */
export const lettermark = (name?: string | null) => (name || '').match(/[a-z0-9]/i)?.[0]?.toUpperCase() || '?';
