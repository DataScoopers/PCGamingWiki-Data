TABLE_NAMES = {
    "AI": "ai",
    "API": "api",
    "Audio": "audio",
    "Availability": "availability",
    "Cloud": "cloud",
    "Company": "companies",
    "Controller": "controller",
    "Engine": "engines",
    "GFWL": "drm_gfwl",
    "Game": "games",
    "GameData": "game_data",
    "GameEngine": "game_engines",
    "Input": "input",
    "L10n": "languages",
    "Middleware": "middleware",
    "Mods": "mods",
    "Multiplayer": "multiplayer",
    "SafeDisc": "drm_safedisc",
    "Software": "software",
    "StarForce": "drm_starforce",
    "StoreFeature": "store_features",
    "StoreKeys": "store_keys",
    "VR": "vr",
    "Video": "video",
    "XDG": "xdg",
}

ONE_TO_ONE_TABLES = {"games", "software", "companies", "engines"}

NAME_STRIP_TABLES = {
    "games__developers",
    "games__publishers",
}
