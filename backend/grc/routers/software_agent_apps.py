"""Application-agent library rows: the products the generic CAIVA application agent
(one binary, ``--app <key>``) recognises. Each row is the AppSpec the agent fetches
from /agents/software-agents/app-spec: how to find the product on Windows
(uninstall DisplayName / Store package / process / service / updater task /
policy key / browser data dir) and on Linux (packages / processes / systemd units
/ policy files / browser data dir). Adding a product = one row here, no rebuild.

aliases: regex matched against a product name or software_key (lower-case) so the
Track-as-asset lookup finds the card ("Google Chrome", "chrome", "WhatsApp Desktop").
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

APP_COLLECTS = ["Version, install path and signed publisher", "Auto-update on or off",
                "Running, starts at boot, listening ports"]
BROWSER_COLLECTS = APP_COLLECTS + ["Managed policies and installed extensions"]


def _app(key: str, name: str, category: str, aliases: str, *, win: Optional[Dict[str, Any]] = None,
         linux: Optional[Dict[str, Any]] = None, kind: str = "app", cis: Optional[str] = None) -> Dict[str, Any]:
    os_list = [o for o, spec in (("linux", linux), ("windows", win)) if spec is not None]
    arch = {o: (["amd64", "arm64"] if o == "linux" else ["amd64"]) for o in os_list}
    return {"key": key, "name": name, "category": category, "level": "app", "built": True, "os": os_list,
            "arch": arch, "aliases": aliases, "kind": kind,
            "collects": BROWSER_COLLECTS if kind == "browser" else APP_COLLECTS,
            "cis": cis or "No CIS benchmark for this product in the library",
            "spec": {"key": key, "name": name, "kind": kind, "win": win or {}, "linux": linux or {}}}


P = "SOFTWARE\\Policies\\"
APP_ENTRIES: List[Dict[str, Any]] = [
    # ── Browsers ──
    _app("chrome", "Google Chrome", "browser", r"google.?chrome(?!.?remote)|^chrome\b(?!.?remote)", kind="browser",
         win={"display": "^Google Chrome$", "procs": ["chrome"], "services": ["gupdate*", "GoogleUpdater*"],
              "tasks": "GoogleUpdate", "policy": [P + "Google\\Chrome", P + "Google\\Update"],
              "ext": ["AppData\\Local\\Google\\Chrome\\User Data"], "exe": ["%ProgramFiles%\\Google\\Chrome\\Application\\chrome.exe"]},
         linux={"packages": ["google-chrome-stable"], "procs": ["chrome"], "policy": ["/etc/opt/chrome/policies/managed/*.json"],
                "ext": [".config/google-chrome"], "bins": ["/opt/google/chrome/chrome"]}),
    _app("edge", "Microsoft Edge", "browser", r"microsoft.?edge(?!.?webview)|^msedge|^edge$", kind="browser",
         win={"display": "^Microsoft Edge$", "procs": ["msedge"], "services": ["edgeupdate*", "MicrosoftEdgeElevationService"],
              "tasks": "MicrosoftEdgeUpdate", "policy": [P + "Microsoft\\Edge", P + "Microsoft\\EdgeUpdate"],
              "ext": ["AppData\\Local\\Microsoft\\Edge\\User Data"],
              "exe": ["%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe"]},
         linux={"packages": ["microsoft-edge-stable"], "procs": ["msedge"], "policy": ["/etc/opt/edge/policies/managed/*.json"],
                "ext": [".config/microsoft-edge"], "bins": ["/opt/microsoft/msedge/msedge"]}),
    _app("firefox", "Mozilla Firefox", "browser", r"firefox", kind="browser",
         win={"display": "Mozilla Firefox", "procs": ["firefox"], "services": ["MozillaMaintenance"],
              "tasks": "Firefox", "policy": [P + "Mozilla\\Firefox"], "ext": ["AppData\\Roaming\\Mozilla\\Firefox\\Profiles"],
              "exe": ["%ProgramFiles%\\Mozilla Firefox\\firefox.exe"]},
         linux={"packages": ["firefox", "firefox-esr"], "procs": ["firefox", "firefox-bin"],
                "policy": ["/etc/firefox/policies/policies.json", "/usr/lib/firefox/distribution/policies.json"],
                "bins": ["/usr/lib/firefox/firefox"]}),
    # ── Communication and meetings ──
    _app("whatsapp", "WhatsApp", "communication", r"whatsapp",
         win={"display": "WhatsApp", "appx": "WhatsAppDesktop", "procs": ["WhatsApp"]}),
    _app("teams", "Microsoft Teams", "communication", r"microsoft.?teams|^teams\b|msteams|ms-teams",
         win={"display": "Microsoft Teams|Teams Machine-Wide", "appx": "MSTeams", "procs": ["ms-teams", "Teams"]},
         linux={"packages": ["teams", "teams-for-linux"], "procs": ["teams", "teams-for-linux"]}),
    _app("slack", "Slack", "communication", r"^slack\b",
         win={"display": "^Slack", "appx": "Slack", "procs": ["slack"]},
         linux={"packages": ["slack-desktop", "slack"], "procs": ["slack"]}),
    _app("zoom", "Zoom", "communication", r"^zoom\b|zoom.?workplace",
         win={"display": "^Zoom", "procs": ["Zoom"], "services": ["ZoomCptService"]},
         linux={"packages": ["zoom"], "procs": ["zoom"]}),
    _app("skype", "Skype", "communication", r"skype",
         win={"display": "^Skype", "appx": "SkypeApp", "procs": ["Skype"]},
         linux={"packages": ["skypeforlinux"], "procs": ["skypeforlinux"]}),
    # ── AI apps ──
    _app("claude", "Claude", "ai", r"^claude\b|anthropic",
         win={"display": "^Claude", "appx": "Claude", "procs": ["claude"]}),
    _app("chatgpt", "ChatGPT desktop", "ai", r"chatgpt|openai",
         win={"display": "ChatGPT", "appx": "OpenAI\\.ChatGPT|ChatGPT", "procs": ["ChatGPT"]}),
    _app("copilot", "Microsoft Copilot", "ai", r"copilot",
         win={"display": "^Copilot|Microsoft 365 Copilot", "appx": "Microsoft\\.Copilot|Microsoft\\.MicrosoftOfficeHub",
              "procs": ["Copilot", "M365Copilot"]}),
    # ── Office and productivity ──
    _app("msoffice", "Microsoft Office / 365", "office", r"microsoft.?office|microsoft.?365|office.?365|^office\b|winword",
         win={"display": "^Microsoft 365|^Microsoft Office (Professional|Standard|Home|LTSC|\\d)", "procs": ["WINWORD", "EXCEL", "OUTLOOK", "POWERPNT"],
              "services": ["ClickToRunSvc"], "tasks": "Office Automatic Updates|Office ClickToRun", "policy": [P + "Microsoft\\Office"],
              "exe": ["%ProgramFiles%\\Microsoft Office\\root\\Office16\\WINWORD.EXE"]}),
    _app("libreoffice", "LibreOffice", "office", r"libreoffice",
         win={"display": "LibreOffice", "procs": ["soffice", "soffice.bin"]},
         linux={"packages": ["libreoffice-core", "libreoffice"], "procs": ["soffice.bin"], "bins": ["/usr/lib/libreoffice/program/soffice"]}),
    _app("acrobat", "Adobe Acrobat / Reader", "office", r"adobe.?acrobat|acrobat.?reader|adobe.?reader|^acrobat",
         win={"display": "Adobe Acrobat", "procs": ["Acrobat", "AcroRd32"], "services": ["AdobeARMservice"],
              "tasks": "Adobe Acrobat Update", "policy": [P + "Adobe"]}),
    # ── Remote access ──
    _app("anydesk", "AnyDesk", "remote", r"anydesk",
         win={"display": "AnyDesk", "procs": ["AnyDesk"], "services": ["AnyDesk*"]},
         linux={"packages": ["anydesk"], "procs": ["anydesk"], "units": ["anydesk"]}),
    _app("teamviewer", "TeamViewer", "remote", r"teamviewer",
         win={"display": "TeamViewer", "procs": ["TeamViewer", "TeamViewer_Service"], "services": ["TeamViewer"]},
         linux={"packages": ["teamviewer"], "procs": ["teamviewerd", "TeamViewer"], "units": ["teamviewerd"]}),
    _app("rdp", "Remote Desktop (RDP)", "remote", r"^(microsoft.?|windows.?)?remote.?desktop|^rdp\b|xrdp|termservice",
         win={"services": ["TermService", "UmRdpService"], "policy": [P + "Microsoft\\Windows NT\\Terminal Services"],
              "exe": ["%SystemRoot%\\System32\\mstsc.exe"]},
         linux={"packages": ["xrdp"], "procs": ["xrdp", "xrdp-sesman"], "units": ["xrdp"]}),
    _app("vnc", "VNC", "remote", r"\bvnc\b|realvnc|tightvnc|ultravnc|tigervnc",
         win={"display": "VNC", "procs": ["vncserver", "winvnc", "tvnserver", "vncviewer"], "services": ["vncserver", "tvnserver", "uvnc_service"]},
         linux={"packages": ["tigervnc-standalone-server", "tightvncserver", "realvnc-vnc-server", "x11vnc"],
                "procs": ["Xvnc", "x11vnc", "vncserver-x11"]}),
    # ── VPN clients ──
    _app("forticlient", "FortiClient", "vpn", r"forticlient",
         win={"display": "FortiClient", "procs": ["FortiClient", "FortiTray"], "services": ["FA_Scheduler", "FortiSslVpnDaemon"]},
         linux={"packages": ["forticlient"], "procs": ["forticlient"]}),
    _app("openvpn", "OpenVPN", "vpn", r"openvpn",
         win={"display": "OpenVPN", "procs": ["openvpn", "openvpn-gui", "OpenVPNConnect"], "services": ["OpenVPNService*", "ovpnagent", "agent_ovpnconnect"]},
         linux={"packages": ["openvpn"], "procs": ["openvpn"], "units": ["openvpn"]}),
    _app("anyconnect", "Cisco AnyConnect / Secure Client", "vpn", r"anyconnect|cisco.?secure.?client",
         win={"display": "Cisco (AnyConnect|Secure Client)", "procs": ["vpnui", "vpnagent", "csc_ui"], "services": ["vpnagent", "csc_vpnagent"]},
         linux={"packages": ["cisco-secure-client-vpn", "anyconnect"], "procs": ["vpnagentd"], "units": ["vpnagentd"]}),
    _app("wireguard", "WireGuard", "vpn", r"wireguard",
         win={"display": "WireGuard", "procs": ["wireguard"], "services": ["WireGuardManager", "WireGuardTunnel*"]},
         linux={"packages": ["wireguard-tools", "wireguard"], "units": ["wg-quick@wg0"]}),
    # ── Security tools ──
    _app("defender", "Microsoft Defender", "security", r"defender|mdatp|msmpeng", cis="CIS Microsoft Defender Antivirus (in library)",
         win={"procs": ["MsMpEng", "MpDefenderCoreService"], "services": ["WinDefend", "Sense", "WdNisSvc"],
              "policy": [P + "Microsoft\\Windows Defender"], "exe": ["%ProgramFiles%\\Windows Defender\\MsMpEng.exe"]},
         linux={"packages": ["mdatp"], "procs": ["wdavdaemon"], "units": ["mdatp"]}),
    _app("crowdstrike", "CrowdStrike Falcon", "security", r"crowdstrike|falcon.?sensor",
         win={"display": "CrowdStrike", "procs": ["CSFalconService"], "services": ["CSFalconService", "CSAgent"]},
         linux={"packages": ["falcon-sensor"], "procs": ["falcon-sensor"], "units": ["falcon-sensor"]}),
    _app("sophos", "Sophos Endpoint", "security", r"sophos",
         win={"display": "Sophos", "procs": ["SophosHealth", "SophosFileScanner", "SEDService"], "services": ["Sophos*", "SAVService"]},
         linux={"packages": ["sophos-spl"], "procs": ["sophos_threat_detector"], "units": ["sophos-spl"]}),
    _app("keepass", "KeePass / KeePassXC", "security", r"keepass",
         win={"display": "KeePass", "procs": ["KeePass", "KeePassXC"]},
         linux={"packages": ["keepassxc", "keepass2"], "procs": ["keepassxc"]}),
    _app("bitwarden", "Bitwarden", "security", r"bitwarden",
         win={"display": "Bitwarden", "procs": ["Bitwarden"]}, linux={"packages": ["bitwarden"], "procs": ["bitwarden"]}),
    _app("onepassword", "1Password", "security", r"1password|one.?password",
         win={"display": "1Password", "procs": ["1Password"]}, linux={"packages": ["1password"], "procs": ["1password"]}),
    # ── Developer tools and runtimes ──
    _app("vscode", "Visual Studio Code", "developer", r"visual.?studio.?code|vs.?code|^code$",
         win={"display": "Microsoft Visual Studio Code", "procs": ["Code"], "policy": [P + "Microsoft\\VSCode"]},
         linux={"packages": ["code"], "procs": ["code"], "bins": ["/usr/share/code/code"]}),
    _app("git", "Git", "developer", r"^git\b(?!.?(hub|lab))",
         win={"display": "^Git$|^Git version", "exe": ["%ProgramFiles%\\Git\\cmd\\git.exe"]},
         linux={"packages": ["git"], "bins": ["/usr/bin/git"]}),
    _app("java", "Java (JDK / JRE)", "developer", r"\bjava\b|\bjdk\b|\bjre\b|openjdk|temurin|corretto",
         win={"display": "Java|JDK|JRE|OpenJDK|Temurin|Corretto", "procs": ["java", "javaw"]},
         linux={"packages": ["default-jre", "openjdk-11-jre-headless", "openjdk-17-jre-headless", "openjdk-21-jre-headless",
                             "java-11-openjdk", "java-17-openjdk", "java-21-openjdk"], "procs": ["java"]}),
    _app("dotnet", ".NET", "developer", r"(^|\s)\.net\b(?!.?framework)|dotnet|asp\.net",
         win={"display": "Microsoft \\.NET (Runtime|SDK)|Microsoft ASP\\.NET Core", "exe": ["%ProgramFiles%\\dotnet\\dotnet.exe"]},
         linux={"packages": ["dotnet-runtime-8.0", "dotnet-sdk-8.0", "aspnetcore-runtime-8.0", "dotnet-runtime-6.0"],
                "bins": ["/usr/bin/dotnet", "/usr/lib/dotnet/dotnet"]}),
    _app("python", "Python", "developer", r"^python\b",
         win={"display": "^Python \\d", "procs": ["python", "pythonw"]},
         linux={"packages": ["python3"], "bins": ["/usr/bin/python3"]}),
    _app("nodejs", "Node.js", "developer", r"node\.?js|^node$",
         win={"display": "^Node\\.js", "procs": ["node"]},
         linux={"packages": ["nodejs"], "procs": ["node"], "bins": ["/usr/bin/node"]}),
    # ── Databases (generic facts where no dedicated collector exists yet) ──
    _app("mongodb", "MongoDB", "database", r"mongo", cis="CIS MongoDB 3.6 to 8 (in library)",
         win={"display": "MongoDB", "procs": ["mongod"], "services": ["MongoDB"]},
         linux={"packages": ["mongodb-org-server", "mongodb-server"], "procs": ["mongod"], "units": ["mongod"]}),
    _app("redis", "Redis", "database", r"\bredis\b",
         win={"display": "Redis", "procs": ["redis-server"], "services": ["Redis"]},
         linux={"packages": ["redis-server", "redis"], "procs": ["redis-server"], "units": ["redis-server", "redis"]}),
    _app("elasticsearch", "Elasticsearch", "database", r"elasticsearch",
         win={"display": "Elasticsearch", "services": ["elasticsearch*"]},
         linux={"packages": ["elasticsearch"], "units": ["elasticsearch"]}),
    _app("cassandra", "Apache Cassandra", "database", r"cassandra", cis="CIS Apache Cassandra 3.11 to 5.0 (in library)",
         linux={"packages": ["cassandra"], "units": ["cassandra"]}),
    # ── Web and app servers ──
    _app("tomcat", "Apache Tomcat", "web", r"tomcat", cis="CIS Apache Tomcat 8 to 10.1 (in library)",
         win={"display": "Apache Tomcat", "procs": ["tomcat9", "tomcat10", "Tomcat9"], "services": ["Tomcat*"]},
         linux={"packages": ["tomcat9", "tomcat10", "tomcat"], "units": ["tomcat9", "tomcat10", "tomcat"]}),
    # ── Mail servers ──
    _app("exchange", "Microsoft Exchange Server", "mail", r"exchange.?server|microsoft.?exchange",
         cis="CIS Microsoft Exchange Server 2019 (in library)",
         win={"display": "Microsoft Exchange Server", "services": ["MSExchangeTransport", "MSExchangeIS", "MSExchangeServiceHost"]}),
    _app("postfix", "Postfix", "mail", r"postfix",
         linux={"packages": ["postfix"], "procs": ["master"], "units": ["postfix"]}),
    # ── Directory services ──
    _app("activedirectory", "Active Directory Domain Services", "directory", r"active.?directory|ad.?domain.?services|^ntds|windows-role-adds",
         win={"services": ["NTDS", "ADWS", "Netlogon", "DNS", "Kdc"], "policy": [P + "Microsoft\\Windows NT\\DNSClient"]}),
    _app("openldap", "OpenLDAP", "directory", r"openldap|slapd",
         linux={"packages": ["slapd", "openldap-servers"], "procs": ["slapd"], "units": ["slapd"]}),
    # ── Containers and virtualization ──
    _app("docker", "Docker", "virtualization", r"\bdocker\b|containerd|moby",
         win={"display": "Docker Desktop", "procs": ["Docker Desktop", "com.docker.backend", "dockerd"], "services": ["com.docker.service", "docker"]},
         linux={"packages": ["docker-ce", "docker.io", "moby-engine"], "procs": ["dockerd"], "units": ["docker"]}),
    _app("kubernetes", "Kubernetes node (kubelet)", "virtualization", r"kubernetes|kubelet",
         win={"services": ["kubelet"], "procs": ["kubelet"]},
         linux={"packages": ["kubelet"], "procs": ["kubelet"], "units": ["kubelet"]}),
    _app("vmware", "VMware Workstation / Tools", "virtualization", r"vmware",
         win={"display": "VMware (Workstation|Tools|Player)", "procs": ["vmware", "vmtoolsd"], "services": ["VMTools", "VMAuthdService"]},
         linux={"packages": ["open-vm-tools"], "procs": ["vmtoolsd"], "units": ["open-vm-tools", "vmtoolsd"]}),
    _app("hyperv", "Hyper-V", "virtualization", r"hyper.?v\b",
         win={"services": ["vmms", "vmcompute"], "procs": ["vmms"]}),
    _app("virtualbox", "Oracle VirtualBox", "virtualization", r"virtualbox",
         win={"display": "VirtualBox", "procs": ["VirtualBox", "VBoxSVC"], "services": ["VBoxSDS"]},
         linux={"packages": ["virtualbox", "virtualbox-7.0"], "procs": ["VBoxSVC"]}),
    # ── Messaging and queues ──
    _app("rabbitmq", "RabbitMQ", "messaging", r"rabbitmq",
         win={"display": "RabbitMQ", "services": ["RabbitMQ"], "procs": ["erl", "erlsrv"]},
         linux={"packages": ["rabbitmq-server"], "procs": ["beam.smp"], "units": ["rabbitmq-server"]}),
    _app("kafka", "Apache Kafka", "messaging", r"\bkafka\b",
         win={"services": ["kafka*"]}, linux={"packages": ["confluent-kafka", "kafka"], "units": ["kafka", "confluent-kafka"]}),
    # ── Monitoring and backup agents ──
    _app("zabbix", "Zabbix agent", "monitoring", r"zabbix",
         win={"display": "Zabbix Agent", "procs": ["zabbix_agentd", "zabbix_agent2"], "services": ["Zabbix Agent*"]},
         linux={"packages": ["zabbix-agent", "zabbix-agent2"], "procs": ["zabbix_agentd", "zabbix_agent2"], "units": ["zabbix-agent", "zabbix-agent2"]}),
    _app("datadog", "Datadog agent", "monitoring", r"datadog",
         win={"display": "Datadog Agent", "services": ["datadogagent"]},
         linux={"packages": ["datadog-agent"], "units": ["datadog-agent"]}),
    _app("veeam", "Veeam agent", "monitoring", r"veeam",
         win={"display": "Veeam (Agent|Backup)", "services": ["VeeamEndpointBackupSvc", "Veeam*"]},
         linux={"packages": ["veeam"], "procs": ["veeamservice"], "units": ["veeamservice"]}),
    # ── File transfer ──
    _app("filezilla", "FileZilla", "transfer", r"filezilla",
         win={"display": "FileZilla", "procs": ["filezilla"], "services": ["filezilla-server"]},
         linux={"packages": ["filezilla"], "procs": ["filezilla"]}),
    _app("winscp", "WinSCP", "transfer", r"winscp", win={"display": "WinSCP", "procs": ["WinSCP"]}),
    # ── Archivers and utilities ──
    _app("7zip", "7-Zip", "utilities", r"7-?zip|p7zip",
         win={"display": "^7-Zip", "exe": ["%ProgramFiles%\\7-Zip\\7z.exe"]},
         linux={"packages": ["p7zip-full", "7zip", "p7zip"], "bins": ["/usr/bin/7z", "/usr/bin/7zz"]}),
    _app("winrar", "WinRAR", "utilities", r"winrar", win={"display": "WinRAR", "exe": ["%ProgramFiles%\\WinRAR\\WinRAR.exe"]}),
]
