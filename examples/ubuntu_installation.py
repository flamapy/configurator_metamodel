"""A configurator for a fresh installation of Ubuntu, made only with the Python interface.

It shows what a configurator can have: every kind of question, conditions, rules between distant
answers, arithmetic, and profiles. Run it to write the feature model in UVL:

    python examples/ubuntu_installation.py

The sizes and the memory of the programs are approximate.
"""
from pathlib import Path
from typing import Any

from flamapy.metamodels.configurator_metamodel.models import (
    Condition,
    ConfiguratorConstraint,
    ConfiguratorModel,
    Option,
    Profile,
    Question,
)
from flamapy.metamodels.configurator_metamodel.transformation import ConfiguratorToFm
from flamapy.metamodels.fm_metamodel.transformations import UVLWriter

UVL_FILE = Path(__file__).parent.parent / 'resources/models/uvl_models/Ubuntu.uvl'


# ----------------------------------------------------------------------------------------------
# The kinds of questions
# ----------------------------------------------------------------------------------------------

def one_of(name: str, title: str, *options: Option, **others: Any) -> Question:
    return Question(name, title, is_group=True, minimum=1, maximum=1, options=list(options),
                    **others)


def some_of(name: str, title: str, *options: Option, maximum: int | None = None,
            **others: Any) -> Question:
    """At least one, and up to *maximum*."""
    return Question(name, title, is_group=True, minimum=1, maximum=maximum,
                    options=list(options), **others)


def form(name: str, title: str, *options: Option, **others: Any) -> Question:
    """Each option is decided apart, or is a number or a text to fill in."""
    return Question(name, title, options=list(options), **others)


def topics(*names: str) -> dict[str, Any]:
    return {'topics': list(names)}


# ----------------------------------------------------------------------------------------------
# The questions
# ----------------------------------------------------------------------------------------------

def ask_about_languages() -> list[Question]:
    return [
        some_of(
            'Languages', 'Which languages do you want to use?',
            Option('English', attributes={'default': True}), Option('Spanish'), Option('French'),
            Option('German'), Option('Portuguese'), Option('Chinese'), Option('Japanese'),
            maximum=3, description='Up to three. You can add more later.',
            attributes=topics('basics')),
        # It depends on several answers.
        one_of(
            'InputMethod', 'How do you want to write Chinese or Japanese?',
            Option('IBus', description='The usual one in GNOME.', attributes={'default': True}),
            Option('Fcitx', 'Fcitx 5', 'More options, and the usual one in KDE Plasma.'),
            label='Input method', shown_if=Condition(['Chinese', 'Japanese']),
            attributes=topics('basics')),
    ]


def ask_about_the_computer() -> list[Question]:
    return [
        form(
            'Computer', 'What does your computer have?',
            Option('Ram', 'Memory (GB)', type='integer', is_required=True, minimum=2,
                   maximum=2048),
            Option('Disk', 'Disk (GB)', type='integer', is_required=True, minimum=25,
                   maximum=64000),
            Option('Laptop', 'It is a laptop'),
            Option('Tpm', 'TPM 2.0 chip',
                   'It keeps the keys of the disk. Most computers since 2016 have it.'),
            attributes=topics('hardware')),
        one_of(
            'Graphics', 'Which graphics card does it have?',
            Option('Intel'),
            Option('Amd', 'AMD'),
            Option('Nvidia', 'NVIDIA', questions=[one_of(
                'Nvidia', 'Which NVIDIA driver do you want?',
                Option('NvidiaDriver', 'The one from NVIDIA', 'Faster, but not free software.',
                       attributes={'size': 2, 'default': True}),
                Option('Nouveau', 'Nouveau', 'Free software, and slower in games.'))]),
            Option('NoGraphics', 'None', 'Usual in servers and virtual machines.'),
            label='Graphics card', attributes=topics('hardware', 'graphics')),
    ]


def ask_about_the_edition() -> list[Question]:
    environment = one_of(
        'Environment', 'Which desktop do you prefer?',
        Option('Gnome', 'GNOME', 'The one of Ubuntu. Simple and modern.',
               attributes={'size': 5, 'memory': 4, 'default': True}),
        Option('Kde', 'KDE Plasma', 'Similar to Windows, and easy to customise.',
               attributes={'size': 6, 'memory': 3}),
        Option('Xfce', description='Light, for old computers.',
               attributes={'size': 3, 'memory': 1}),
        label='Desktop environment', attributes=topics('appearance'))
    appearance = form(
        'Appearance', 'How should it look?',
        Option('DarkMode', 'Dark mode'),
        Option('Scale', 'Size of the text and the windows', '1 is normal, and 2 is twice as big.',
               type='real', minimum=1, maximum=3),
        Option('AutomaticLogin', 'Start without asking for the password',
               'Anyone who turns on the computer can use your account.',
               attributes={'expert': True}),
        attributes=topics('appearance'))
    services = form(
        'Services', 'What will the server offer?',
        Option('Nginx', 'Web server (Nginx)', attributes={'size': 1, 'memory': 1}),
        Option('Postgres', 'Database (PostgreSQL)', attributes={'size': 1, 'memory': 2}),
        Option('Samba', 'Shared folders (Samba)', attributes={'size': 1, 'memory': 1}),
        Option('Nextcloud', 'Your own cloud (Nextcloud)', 'It needs the web server and the '
               'database.', attributes={'size': 2, 'memory': 2}),
        attributes=topics('services'))
    return [one_of(
        'Edition', 'What will this computer be?',
        Option('Desktop', 'A personal computer', 'With windows, a browser and applications.',
               attributes={'default': True}, questions=[environment, appearance]),
        Option('Server', 'A server', 'Without a desktop. You control it with commands.',
               attributes={'size': 2, 'memory': 1}, questions=[services]),
        attributes=topics('basics'))]


def ask_about_the_disk() -> list[Question]:
    return [
        one_of(
            'Systems', 'What will be on the disk?',
            Option('OnlyUbuntu', 'Only Ubuntu', 'It erases the disk.',
                   attributes={'default': True}),
            Option('DualBoot', 'Ubuntu and Windows', 'You choose one when the computer starts.',
                   questions=[form('DualBoot', 'How much space does Windows keep?', Option(
                       'WindowsSpace', 'For Windows (GB)', type='integer', is_required=True,
                       minimum=64))]),
            label='Operating systems', attributes=topics('disk')),
        one_of(
            'FileSystem', 'Which file system do you want?',
            Option('Ext4', 'ext4', 'Fast and proven.', attributes={'default': True}),
            Option('Btrfs', description='It can go back to a previous state of the system.'),
            Option('Zfs', 'ZFS', 'For servers with a lot of data.',
                   attributes={'memory': 1, 'expert': True}),
            label='File system', attributes=topics('disk')),
        one_of(
            'Partitions', 'How do you want to divide the space of Ubuntu?',
            Option('Automatic', 'Automatically', attributes={'default': True}),
            Option('Custom', 'I choose the sizes', questions=[form(
                'Custom', 'How big is each partition?',
                Option('Root', 'System (GB)', 'Ubuntu and the programs.', type='integer',
                       is_required=True, minimum=15),
                Option('Home', 'Your files (GB)', 'They stay if you install the system again.',
                       type='integer', minimum=5),
                Option('Swap', 'Swap (GB)', 'It helps when the memory is full.', type='integer',
                       minimum=1))]),
            attributes=topics('disk')),
    ]


def ask_about_security() -> list[Question]:
    unlock = some_of(
        'Encryption', 'How do you want to unlock the disk?',
        Option('Passphrase', 'With a passphrase', attributes={'default': True}),
        Option('TpmUnlock', 'Automatically, with the TPM chip',
               'Only this computer can read the disk.'),
        Option('RecoveryKey', 'With a recovery key', 'To print it and keep it in a safe place.'),
        maximum=2)
    login = some_of(
        'Ssh', 'How will you log in from other computers?',
        Option('KeyLogin', 'With a key', 'The safest way.', attributes={'default': True},
               questions=[form('KeyLogin', 'Whose public keys are they?', Option(
                   'GitHubUser', 'User of GitHub', type='string', is_required=True))]),
        Option('PasswordLogin', 'With the password'))
    port = form('Connection', 'Which port will it use?', Option(
        'SshPort', 'Port', 'The usual one is 22.', type='integer', is_required=True, minimum=22,
        maximum=65535), label='SSH port')
    return [
        form(
            'Protection', 'How do you want to protect it?',
            Option('SecureBoot', 'Secure Boot', 'The computer only starts signed systems.',
                   attributes={'default': True}),
            Option('ModuleKey', 'My own key for extra drivers',
                   'Secure Boot only accepts drivers that are signed.',
                   attributes={'expert': True}),
            Option('Encryption', 'Encrypt the disk',
                   'Without the key, nobody can read your files.', questions=[unlock]),
            Option('Firewall', attributes={'default': True}),
            Option('Ssh', 'Remote access (SSH)', 'To control it from another computer.',
                   questions=[login, port]),
            Option('Fail2ban', 'Block who tries many passwords (Fail2ban)'),
            attributes=topics('security')),
        # It depends on two answers at the same time.
        one_of(
            'RemoteUnlock', 'Who unlocks the disk when the server restarts?',
            Option('AtTheServer', 'Someone next to the server'),
            Option('FromAway', 'I do, from another computer', 'With Dropbear, a small SSH server.'),
            label='Unlock the server',
            shown_if=Condition(['Server', 'Encryption'], needs_all=True),
            attributes=topics('security')),
    ]


def ask_about_the_account() -> list[Question]:
    return [form(
        'Account', 'Who will use it?',
        Option('UserName', 'User name', type='string', is_required=True),
        Option('ComputerName', 'Name of the computer', 'The other computers will see it.',
               type='string', is_required=True),
        Option('TimeZone', 'Time zone', 'For example, Europe/Madrid.', type='string',
               is_required=True),
        attributes=topics('basics'))]


def ask_about_the_network() -> list[Question]:
    return [
        some_of(
            'Network', 'How does it connect to the Internet?',
            Option('Cable', attributes={'default': True}),
            Option('Wifi', 'Wi-Fi', questions=[form('Wifi', 'What is your network?', Option(
                'NetworkName', 'Name of the network', type='string', is_required=True))]),
            attributes=topics('network')),
        one_of(
            'Address', 'Which address will it have on the network?',
            Option('AutomaticAddress', 'The one that the router gives',
                   attributes={'default': True}),
            Option('FixedAddress', 'Always the same', 'Better for a server.', questions=[form(
                'FixedAddress', 'What is its address?',
                Option('IpAddress', 'Address', 'For example, 192.168.1.10/24.', type='string',
                       is_required=True),
                Option('Gateway', 'Address of the router', type='string', is_required=True))]),
            attributes=topics('network')),
    ]


def ask_about_programs() -> list[Question]:
    development = [
        some_of(
            'Development', 'Which languages do you program in?',
            Option('Python', attributes={'size': 1, 'default': True}),
            Option('JavaScript', attributes={'size': 1}),
            Option('Java', attributes={'size': 1}),
            Option('Rust', attributes={'size': 2}),
            Option('Cpp', 'C and C++', attributes={'size': 1})),
        form(
            'DeveloperTools', 'Which tools do you need?',
            Option('VsCode', 'Visual Studio Code', attributes={'size': 1, 'memory': 1}),
            Option('Containers', 'Containers', 'To run programs apart from the system.',
                   questions=[one_of(
                       'Containers', 'With which program?',
                       Option('Docker', attributes={'size': 3, 'memory': 1}),
                       Option('Podman', attributes={'size': 2, 'memory': 1, 'default': True}))]),
            Option('Kubernetes', 'Local Kubernetes', attributes={'size': 5, 'memory': 4}),
            Option('VirtualBox', 'Virtual machines (VirtualBox)',
                   'It installs its own drivers.', attributes={'size': 2, 'memory': 4}),
            label='Developer tools'),
    ]
    return [form(
        'Programs', 'What do you want to do with it?',
        Option('Office', 'Documents and spreadsheets', attributes={'size': 2}),
        Option('Development', 'Program', attributes=topics('development'),
               questions=development),
        Option('Games', 'Play', attributes=topics('games'), questions=[some_of(
            'Games', 'Where are your games?',
            Option('Steam', attributes={'size': 2, 'memory': 4, 'default': True}),
            Option('Lutris', 'Epic, GOG and others (Lutris)',
                   attributes={'size': 2, 'memory': 4}))]),
        Option('Creation', 'Create images and videos', questions=[some_of(
            'Creation', 'What do you create?',
            Option('Photos', 'Photos (GIMP)', attributes={'size': 1, 'memory': 2}),
            Option('Videos', 'Videos (Kdenlive)', attributes={'size': 1, 'memory': 4}),
            Option('Animation', '3D (Blender)', attributes={'size': 2, 'memory': 8}))]),
        Option('ArtificialIntelligence', 'Run AI models', questions=[form(
            'ArtificialIntelligence', 'What do you need for AI?',
            Option('LocalModels', 'Language models (Ollama)',
                   attributes={'size': 20, 'memory': 8}),
            Option('Cuda', 'Use the NVIDIA card (CUDA)', attributes={'size': 8}))]),
        # Nobody chooses it: it follows from the others.
        Option('ExternalSources', 'Sources that are not from Ubuntu',
               attributes={'hidden': True}))]


def ask_about_maintenance() -> list[Question]:
    return [
        one_of(
            'Updates', 'How do you want to update it?',
            Option('SecurityUpdates', 'Only security, automatically',
                   attributes={'default': True}),
            Option('AllUpdates', 'Everything, automatically', questions=[form(
                'AllUpdates', 'At what time can it restart?', Option(
                    'RestartHour', 'Hour (0 to 23)', type='integer', is_required=True, minimum=0,
                    maximum=23))]),
            Option('ManualUpdates', 'I do it myself'),
            attributes=topics('maintenance')),
        form(
            'Maintenance', 'What else do you want to keep it healthy?',
            Option('UbuntuPro', 'Ubuntu Pro', 'More years of security updates.'),
            Option('Livepatch', 'Update the kernel without restarting'),
            Option('Snapshots', 'Go back to a previous state of the system'),
            Option('Backup', 'Copies of my files', questions=[
                one_of('Backup', 'Where do you keep the copies?',
                       Option('ExternalDisk', 'An external disk', attributes={'default': True}),
                       Option('OtherComputer', 'Another computer'),
                       Option('Cloud', 'The cloud')),
                form('Schedule', 'How often?',
                     Option('EveryDays', 'Days between copies', type='integer', is_required=True,
                            minimum=1, maximum=30),
                     Option('KeepDays', 'Days to keep each copy', type='integer',
                            is_required=True, minimum=1, maximum=365),
                     label='Frequency of the copies')]),
            attributes=topics('maintenance')),
        form(
            'Power', 'How do you want to save battery?',
            Option('PowerSaving', 'Save power without the charger', attributes={'default': True}),
            Option('Hibernation', 'Hibernate', 'It turns off and keeps your open programs. It '
                   'needs as much swap as memory.'),
            label='Battery', shown_if=Condition(['Laptop']), attributes=topics('hardware')),
    ]


# ----------------------------------------------------------------------------------------------
# The rules
# ----------------------------------------------------------------------------------------------

REQUIRES = [
    ('TpmUnlock', 'Tpm'), ('TpmUnlock', 'SecureBoot'), ('Office', 'Desktop'),
    ('Games', 'Desktop'), ('Creation', 'Desktop'), ('VsCode', 'Desktop'),
    ('VirtualBox', 'Desktop'), ('Cuda', 'NvidiaDriver'), ('Kubernetes', 'Containers'),
    ('Nextcloud', 'Nginx'), ('Nextcloud', 'Postgres'), ('Livepatch', 'UbuntuPro'),
    ('PasswordLogin', 'Fail2ban'), ('Fail2ban', 'Ssh'),
]
EXCLUDES = [
    ('Hibernation', 'SecureBoot'), ('Hibernation', 'Zfs'), ('Zfs', 'DualBoot'),
    ('Server', 'DualBoot'), ('Server', 'Laptop'), ('Desktop', 'NoGraphics'),
]
OTHERS = [
    # Several options at the same time.
    'Snapshots => Btrfs | Zfs',
    'SecureBoot & VirtualBox => ModuleKey',
    'ExternalSources <=> VsCode | Docker | Lutris | LocalModels',
    # The space: the partitions fit on the disk, and the programs on their partition.
    'Root + Home + Swap + WindowsSpace <= Disk',
    'sum(size) + 10 + WindowsSpace <= Disk',
    'Custom => sum(size) + 10 <= Root',
    # The games are with the files of the user.
    'Games => Disk >= 100',
    'Games & Home => Home >= 60',
    # The memory: for the programs, if all are open, and to hibernate.
    'sum(memory) <= Ram',
    'Hibernation => Swap >= Ram',
    # Each copy is kept until the next one.
    'Backup => KeepDays >= EveryDays',
    # The texts.
    'len(UserName) >= 1', 'len(UserName) <= 32', "!(UserName == 'root')",
    'len(ComputerName) >= 1', 'len(ComputerName) <= 63',
    'Wifi => len(NetworkName) <= 32',
]


# ----------------------------------------------------------------------------------------------
# The profiles
# ----------------------------------------------------------------------------------------------

PROFILES = [
    Profile(
        'beginner', 'I am new to Linux', 'Few questions, and safe answers for the rest.',
        first=['basics', 'Programs'], last=['Maintenance'],
        skip=['FileSystem', 'Partitions', 'Address', 'Protection', 'Updates', 'Development',
              'ArtificialIntelligence'],
        values={'Desktop': True, 'Gnome': True, 'Ext4': True, 'Automatic': True,
                'AutomaticAddress': True, 'SecureBoot': True, 'Firewall': True,
                'SecurityUpdates': True}),
    Profile(
        'developer', 'I am a developer', 'It starts with the languages and the tools.',
        first=['development', 'hardware'], last=['appearance', 'basics'],
        values={'Desktop': True, 'Development': True, 'Containers': True, 'Firewall': True}),
    Profile(
        'gamer', 'I want to play', 'It starts with the games and the graphics card.',
        first=['games', 'graphics', 'hardware'], last=['security', 'maintenance'],
        skip=['Development', 'ArtificialIntelligence', 'Server', 'Zfs'],
        values={'Desktop': True, 'Games': True, 'Steam': True}),
    Profile(
        'administrator', 'I manage servers', 'It starts with the services, the disk and security.',
        first=['services', 'disk', 'security', 'network'], last=['Languages'],
        skip=['Games', 'Creation', 'Office', 'Laptop'],
        values={'Server': True, 'NoGraphics': True, 'OnlyUbuntu': True, 'Ssh': True,
                'KeyLogin': True, 'SshPort': 22, 'Firewall': True, 'English': True}),
    Profile(
        'privacy', 'I care about my privacy', 'It starts with how to protect the computer.',
        first=['security', 'maintenance'], last=['appearance'],
        values={'SecureBoot': True, 'Encryption': True, 'Passphrase': True, 'RecoveryKey': True,
                'Firewall': True, 'Backup': True}),
]


def create_configurator() -> ConfiguratorModel:
    return ConfiguratorModel(
        'Ubuntu', 'Installation of Ubuntu',
        'Answer some questions to get an installation that fits you and your computer.',
        questions=[
            *ask_about_languages(), *ask_about_the_computer(), *ask_about_the_edition(),
            *ask_about_programs(), *ask_about_the_disk(), *ask_about_security(),
            *ask_about_the_network(), *ask_about_the_account(), *ask_about_maintenance()],
        constraints=[
            *(ConfiguratorConstraint('requires', *pair) for pair in REQUIRES),
            *(ConfiguratorConstraint('excludes', *pair) for pair in EXCLUDES),
            *(ConfiguratorConstraint('other', text=text) for text in OTHERS)],
        profiles=PROFILES)


def main() -> None:
    feature_model = ConfiguratorToFm(create_configurator()).transform()
    UVLWriter(str(UVL_FILE), feature_model).transform()
    print(f'{UVL_FILE.name}: {len(feature_model.get_features())} features and '
          f'{len(feature_model.get_constraints())} constraints.')


if __name__ == '__main__':
    main()
