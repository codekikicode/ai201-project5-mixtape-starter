"""
tests/test_playlist_regression.py — Regression test for Bug #5

This test would have caught the off-by-one slice error in
get_playlist_songs() before it was introduced.
"""

import pytest
from app import create_app, db
from models import Playlist, Song, User, playlist_entries


@pytest.fixture
def app():
    app = create_app()
    app.config.update({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def test_get_playlist_songs_returns_all_songs(app):
    """
    Regression test: get_playlist_songs() must return every song
    in a playlist, including the last one.

    Bug #5: The function used songs[:-1] which silently dropped
    the final song from every playlist.
    """
    with app.app_context():
        # Create test data
        user = User(username="testuser", email="test@test.com")
        db.session.add(user)
        db.session.flush()

        playlist = Playlist(name="Test Playlist", created_by=user.id)
        db.session.add(playlist)
        db.session.flush()

        songs = []
        for i in range(5):
            song = Song(
                title=f"Song {i}",
                artist="Test Artist",
                shared_by=user.id,
            )
            db.session.add(song)
            songs.append(song)
        db.session.flush()

        # Add songs to playlist with positions 0, 1, 2, 3, 4
        for i, song in enumerate(songs):
            db.session.execute(
                playlist_entries.insert().values(
                    playlist_id=playlist.id,
                    song_id=song.id,
                    position=i,
                    added_by=user.id,
                )
            )
        db.session.commit()

        # Import the service function
        from services.playlist_service import get_playlist_songs

        # Call the function
        result = get_playlist_songs(playlist.id)

        # ASSERT: All 5 songs must be returned, including the last one
        assert len(result) == 5, (
            f"Expected 5 songs, got {len(result)}. "
            f"Bug #5 regression: last song is missing."
        )

        # Verify order is preserved
        titles = [s["title"] for s in result]
        assert titles == ["Song 0", "Song 1", "Song 2", "Song 3", "Song 4"]