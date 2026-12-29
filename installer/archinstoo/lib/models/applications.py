from dataclasses import dataclass, fields
from enum import Enum, StrEnum, auto
from typing import (
	TYPE_CHECKING,
	Any,
	NotRequired,
	Self,
	TypedDict,
	get_args,
	get_origin,
	override,
)

if TYPE_CHECKING:
	from collections.abc import Mapping


class PowerManagement(StrEnum):
	PPD = 'power-profiles-daemon'
	TUNED = auto()


class PowerManagementConfigSerialization(TypedDict):
	power_management: str


class CPUScheduler(StrEnum):
	# values match scx_loader's scheduler names (binaries in scx-scheds)
	BEERLAND = 'scx_beerland'
	BPFLAND = 'scx_bpfland'
	CAKE = 'scx_cake'
	COSMOS = 'scx_cosmos'
	FLASH = 'scx_flash'
	FLOW = 'scx_flow'
	FORGE = 'scx_forge'
	LAVD = 'scx_lavd'
	P2DQ = 'scx_p2dq'
	PANDEMONIUM = 'scx_pandemonium'
	RUSTLAND = 'scx_rustland'
	RUSTY = 'scx_rusty'
	TICKLESS = 'scx_tickless'


# per upstream sched-ext/scx maturity table; rest are production-ready
EXPERIMENTAL_CPU_SCHEDULERS = frozenset(
	{
		CPUScheduler.CAKE,
		CPUScheduler.FLOW,
		CPUScheduler.FORGE,
		CPUScheduler.TICKLESS,
	}
)


class CPUSchedulerConfigSerialization(TypedDict):
	scheduler: str


class BluetoothConfigSerialization(TypedDict):
	enabled: bool


class ThunderboltConfigSerialization(TypedDict):
	enabled: bool


class Audio(StrEnum):
	PIPEWIRE = auto()
	PULSEAUDIO = auto()


class AudioConfigSerialization(TypedDict):
	audio: str
	users: NotRequired[list[str]]


class PrintServiceConfigSerialization(TypedDict):
	enabled: bool


class MediaCodecsConfigSerialization(TypedDict):
	enabled: bool


class FlatpakConfigSerialization(TypedDict):
	enabled: bool


class Firewall(StrEnum):
	UFW = auto()
	FWD = 'firewalld'


class FirewallConfigSerialization(TypedDict):
	firewall: str


class Management(StrEnum):
	GIT = 'git'
	OPENSSH = 'openssh'
	WGET = 'wget'
	BASE_DEVEL = 'base-devel'
	MAN = 'man-db'
	PACMAN_CONTRIB = 'pacman-contrib'
	REFLECTOR = 'reflector'
	# modules-load.d entry so wine finds /dev/ntsync (kernels ship the module
	# but nothing autoloads it) docs.kernel.org/userspace-api/ntsync.html
	NTSYNC = 'ntsync-autoload'


class ManagementConfigSerialization(TypedDict):
	tools: list[str]


class Monitor(StrEnum):
	HTOP = auto()
	BTOP = auto()
	BOTTOM = auto()


class MonitorConfigSerialization(TypedDict):
	monitor: str


class Editor(StrEnum):
	VI = auto()
	NANO = auto()
	MICRO = auto()
	VIM = auto()
	NEOVIM = auto()
	EMACS = auto()

	@property
	def packages(self) -> list[str]:
		# vi is provided by a differently named package
		return ['ex-vi-compat'] if self is Editor.VI else [self.value]

	@property
	def binary(self) -> str:
		# what lands in EDITOR= in /etc/environment
		return 'nvim' if self is Editor.NEOVIM else self.value


class EditorConfigSerialization(TypedDict):
	editor: str


class Terminal(StrEnum):
	ALACRITTY = auto()
	FOOT = auto()
	KITTY = auto()
	GHOSTTY = auto()
	KONSOLE = auto()
	WEZTERM = auto()
	XTERM = auto()
	PTYXIS = auto()

	@property
	def packages(self) -> list[str]:
		# package and binary share a name for every entry
		return [self.value]


class TerminalConfigSerialization(TypedDict):
	terminal: str


class Security(StrEnum):
	APPARMOR = auto()
	FIREJAIL = auto()
	BUBBLEWRAP = auto()
	FAIL2BAN = auto()
	PAM_U2F = 'pam-u2f'
	SBCTL = auto()
	AUDIT = auto()


class SecurityConfigSerialization(TypedDict):
	tools: list[str]


class ApplicationSerialization(TypedDict):
	bluetooth_config: NotRequired[BluetoothConfigSerialization]
	thunderbolt_config: NotRequired[ThunderboltConfigSerialization]
	audio_config: NotRequired[AudioConfigSerialization]
	power_management_config: NotRequired[PowerManagementConfigSerialization]
	cpu_scheduler_config: NotRequired[CPUSchedulerConfigSerialization]
	print_service_config: NotRequired[PrintServiceConfigSerialization]
	media_codecs_config: NotRequired[MediaCodecsConfigSerialization]
	flatpak_config: NotRequired[FlatpakConfigSerialization]
	firewall_config: NotRequired[FirewallConfigSerialization]
	management_config: NotRequired[ManagementConfigSerialization]
	monitor_config: NotRequired[MonitorConfigSerialization]
	editor_config: NotRequired[EditorConfigSerialization]
	terminal_config: NotRequired[TerminalConfigSerialization]
	security_config: NotRequired[SecurityConfigSerialization]


@dataclass
class _Category:
	# the first dataclass field: an enum, a bool, or a list of enums. json()
	# and parse_arg() read it off the field, so a category is its declaration
	@property
	def value(self) -> Any:  # noqa: ANN401 - whatever the category declares
		return getattr(self, fields(self)[0].name)

	def json(self) -> dict[str, Any]:
		name, value = fields(self)[0].name, self.value
		if isinstance(value, list):
			return {name: [v.value for v in value]}
		return {name: value.value if isinstance(value, Enum) else value}

	@classmethod
	def parse_arg(cls, arg: Mapping[str, Any]) -> Self:
		spec = fields(cls)[0]
		raw = arg[spec.name]
		if get_origin(spec.type) is list:
			(member,) = get_args(spec.type)
			return cls(**{spec.name: [member(v) for v in raw]})
		if isinstance(spec.type, type) and issubclass(spec.type, Enum):
			return cls(**{spec.name: spec.type(raw)})
		return cls(**{spec.name: raw})


@dataclass
class AudioConfiguration(_Category):
	audio: Audio
	# usernames it is enabled for, None is every one
	users: list[str] | None = None

	@override
	def json(self) -> dict[str, Any]:
		data = super().json()
		return data if self.users is None else data | {'users': self.users}

	@classmethod
	@override
	def parse_arg(cls, arg: Mapping[str, Any]) -> Self:
		config = super().parse_arg(arg)
		config.users = arg.get('users')
		return config


@dataclass
class BluetoothConfiguration(_Category):
	enabled: bool


@dataclass
class ThunderboltConfiguration(_Category):
	enabled: bool


@dataclass
class PowerManagementConfiguration(_Category):
	power_management: PowerManagement


@dataclass
class CPUSchedulerConfiguration(_Category):
	scheduler: CPUScheduler


@dataclass
class PrintServiceConfiguration(_Category):
	enabled: bool


@dataclass
class MediaCodecsConfiguration(_Category):
	enabled: bool


@dataclass
class FlatpakConfiguration(_Category):
	enabled: bool


@dataclass
class FirewallConfiguration(_Category):
	firewall: Firewall


@dataclass
class ManagementConfiguration(_Category):
	tools: list[Management]


@dataclass
class MonitorConfiguration(_Category):
	monitor: Monitor


@dataclass
class EditorConfiguration(_Category):
	editor: Editor


@dataclass
class TerminalConfiguration(_Category):
	terminal: Terminal


@dataclass
class SecurityConfiguration(_Category):
	tools: list[Security]


@dataclass
class ApplicationConfiguration:
	bluetooth_config: BluetoothConfiguration | None = None
	thunderbolt_config: ThunderboltConfiguration | None = None
	audio_config: AudioConfiguration | None = None
	power_management_config: PowerManagementConfiguration | None = None
	cpu_scheduler_config: CPUSchedulerConfiguration | None = None
	print_service_config: PrintServiceConfiguration | None = None
	media_codecs_config: MediaCodecsConfiguration | None = None
	flatpak_config: FlatpakConfiguration | None = None
	firewall_config: FirewallConfiguration | None = None
	management_config: ManagementConfiguration | None = None
	monitor_config: MonitorConfiguration | None = None
	editor_config: EditorConfiguration | None = None
	terminal_config: TerminalConfiguration | None = None
	security_config: SecurityConfiguration | None = None

	@classmethod
	def _config_parsers(cls) -> dict[str, type]:
		# every field is `<Category>Configuration | None`; the
		# class is the first arm
		return {f.name: get_args(f.type)[0] for f in fields(cls)}

	@classmethod
	def parse_arg(
		cls,
		args: ApplicationSerialization | None = None,
	) -> Self:
		app_config = cls()

		if args:
			for attr, parser_cls in cls._config_parsers().items():
				if (value := args.get(attr)) is not None:
					setattr(
						app_config,
						attr,
						parser_cls.parse_arg(value),  # type: ignore[attr-defined]
					)
					# a new category is a field here and in
					# ApplicationSerialization; the rest of the flow
					# is in .github/API_REF.md, "Add an application"

		return app_config

	def json(self) -> ApplicationSerialization:
		return {
			attr: obj.json()
			for attr in self._config_parsers()
			if (obj := getattr(self, attr))
		}  # type: ignore[return-value]
