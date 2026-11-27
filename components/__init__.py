"""Register the components available to the dashboard and settings page."""
from .codex import COMPONENT as codex
from .gemini import COMPONENT as gemini
from .github import COMPONENT as github
from .pet_panda import COMPONENT as panda
from .pet_corgi import COMPONENT as corgi
from .gta6 import COMPONENT as gta6
from .zelda_ocarina import COMPONENT as zelda_ocarina
from .xusong_lyrics import COMPONENT as xusong_lyrics
from .oa_tasks import COMPONENTS as oa_tasks

COMPONENTS = {component['id']: component for component in (codex, gemini, github, panda, corgi, gta6, zelda_ocarina, xusong_lyrics, *oa_tasks)}
