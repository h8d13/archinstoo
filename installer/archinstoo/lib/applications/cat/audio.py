from typing import TYPE_CHECKING

from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.applications import Audio, AudioConfiguration
from archinstoo.lib.models.service import UserService
from archinstoo.lib.output import debug

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer


class AudioApp:
	@property
	def pulseaudio_packages(self) -> list[str]:
		return [
			'pulseaudio',
		]

	@property
	def pipewire_packages(self) -> list[str]:
		return [
			'pipewire',
			'pipewire-alsa',
			'pipewire-jack',
			'pipewire-pulse',
			'gst-plugin-pipewire',
			'libpulse',
			'wireplumber',
			# realtime scheduling; only ever as optional (and in
			# pulse-audio) but we pin it here.
			'rtkit',
		]

	# both go in with either audio server, when the driver is loaded
	@property
	def sof_packages(self) -> list[str]:
		return ['sof-firmware']

	@property
	def alsa_packages(self) -> list[str]:
		return ['alsa-firmware']

	def provision(
		self,
		install_session: Installer,
		audio_config: AudioConfiguration,
		users: list[str],
	) -> None:
		# the package scriptlets enable the sockets for every user: take that
		# back, then enable them for these ones
		sockets = [f'{audio_config.audio.value}.socket']
		if audio_config.audio is Audio.PIPEWIRE:
			sockets.append('pipewire-pulse.socket')

		install_session.arch_chroot(
			['systemctl', '--global', 'disable', *sockets]
		)
		install_session.enable_services_from_config(
			[UserService(unit, user) for user in users for unit in sockets]
		)

	def install(
		self,
		install_session: Installer,
		audio_config: AudioConfiguration,
	) -> None:
		debug(f'Installing audio server: {audio_config.audio.value}')

		if SysInfo.requires_sof_fw():
			install_session.add_additional_packages(self.sof_packages)

		if SysInfo.requires_alsa_fw():
			install_session.add_additional_packages(self.alsa_packages)

		match audio_config.audio:
			case Audio.PIPEWIRE:
				install_session.add_additional_packages(
					self.pipewire_packages
				)
			case Audio.PULSEAUDIO:
				install_session.add_additional_packages(
					self.pulseaudio_packages
				)
