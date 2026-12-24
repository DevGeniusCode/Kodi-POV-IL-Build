import xbmc, xbmcgui, xbmcvfs
import datetime as dt
import sqlite3 as database
import time
import json
import re

# logger = xbmc.log

settings_path = xbmcvfs.translatePath(
    "special://profile/addon_data/script.fentastic.helper/"
)
ratings_database_path = xbmcvfs.translatePath(
    "special://profile/addon_data/script.fentastic.helper/ratings_cache.db"
)


class MDbListAPI:
    """The ratings database: what MDBList answered, for 7 days. ratings_fetcher.py asks MDBList itself."""

    def __init__(self):
        self.connect_database()

    def connect_database(self):
        if not xbmcvfs.exists(settings_path):
            xbmcvfs.mkdir(settings_path)
        self.dbcon = database.connect(ratings_database_path, timeout=60)
        self.dbcon.execute(
            """
        CREATE TABLE IF NOT EXISTS ratings (
            imdb_id TEXT PRIMARY KEY,
            ratings TEXT,
            last_updated TIMESTAMP
        );
        """
        )
        self.dbcur = self.dbcon.cursor()

    def close(self):
        self.dbcon.close()

    def datetime_workaround(self, data, str_format):
        try:
            datetime_object = dt.datetime.strptime(data, str_format)
        except:
            datetime_object = dt.datetime(*(time.strptime(data, str_format)[0:6]))
        return datetime_object

    def insert_or_update_ratings(self, imdb_id, ratings):
        ratings_data = json.dumps(ratings)
        self.dbcur.execute(
            """
            INSERT OR REPLACE INTO ratings (imdb_id, ratings, last_updated)
            VALUES (?, ?, ?)
            """,
            (imdb_id, ratings_data, dt.datetime.now()),
        )
        self.dbcon.commit()

    def delete_all_ratings(self):
        self.dbcur.execute("DELETE FROM ratings")
        self.dbcon.commit()
        dialog = xbmcgui.Dialog()
        dialog.ok("FENtastic", "All ratings have been cleared from the database.")

    def get_cached_info(self, imdb_id):
        self.dbcur.execute(
            "SELECT imdb_id, ratings, last_updated FROM ratings WHERE imdb_id=?",
            (imdb_id,),
        )
        entry = self.dbcur.fetchone()
        if entry:
            _, ratings_data, last_updated = entry
            ratings = json.loads(ratings_data)
            last_updated_date = self.datetime_workaround(
                last_updated, "%Y-%m-%d %H:%M:%S.%f"
            )
            if dt.datetime.now() - last_updated_date < dt.timedelta(days=7):
                return ratings
        return None


def play_trailer_in_window(play_url):
    list_item = xbmcgui.ListItem(path=play_url)
    xbmc.Player().play(play_url, list_item)


def play_trailer():
    if xbmc.getCondVisibility("!String.IsEmpty(Skin.String(mdblist_api_key))"):
        trailer_url = xbmc.getInfoLabel("Window.Property(fentastic.trailer)")
        if trailer_url:
            match = re.search(r"v=([a-zA-Z0-9_-]+)", trailer_url)
            if match:
                video_id = match.group(1)
                xbmc.executebuiltin("Skin.SetBool(TrailerPlaying)")
                play_url = "plugin://plugin.video.youtube/play/?video_id=" + video_id
                play_trailer_in_window(play_url)


def set_api_key():
    keyboard = xbmc.Keyboard("", "Enter MDbList API Key")
    keyboard.doModal()
    api_key = keyboard.getText().strip() if keyboard.isConfirmed() else ""
    if api_key:
        xbmc.executebuiltin(f"Skin.SetString(mdblist_api_key,{api_key})")
