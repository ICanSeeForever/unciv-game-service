import com.unciv.UncivGame;
import com.unciv.app.desktop.CreateGameFromSettings;
import com.unciv.app.desktop.GameConfig;
import com.unciv.json.UncivJsonKt;
import com.unciv.logic.GameInfo;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.multiplayer.storage.MultiplayerServer;
import com.unciv.models.metadata.GameParameters;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.RulesetCache;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import kotlin.coroutines.EmptyCoroutineContext;
import kotlinx.coroutines.BuildersKt;

/** Publish an already validated staged game, never generate a map.
 * Authentication and save/preview upload are the exact selected engine methods.
 * All stdout is private subprocess output (never forwarded to public task logs).
 */
public final class CreationPublisher {
    public static void main(String[] args) {
        try {
            UncivGame app = new UncivGame(true);
            UncivGame.Companion.setCurrent(app);
            app.setSettings(new GameSettings());
            RulesetCache.INSTANCE.loadRulesets(true, false);
            GameConfig config = UncivJsonKt.json().fromJson(
                GameConfig.class, Files.readString(Path.of(args[0])));
            GameInfo game = UncivFiles.Companion.gameInfoFromString(
                Files.readString(Path.of(args[1])));
            if (!game.getGameParameters().isOnlineMultiplayer())
                throw new IllegalArgumentException("Online multiplayer required for publication");
            // Match --creategame setup exactly, including registration, password
            // validation and engine-specific storage headers.
            Method setup = CreateGameFromSettings.class.getDeclaredMethod(
                "setupMultiplayer", GameParameters.class, String.class);
            setup.setAccessible(true);
            setup.invoke(CreateGameFromSettings.INSTANCE,
                game.getGameParameters(), config.getServerPassword());
            app.setGameInfo(game);
            MultiplayerServer server = new MultiplayerServer();
            BuildersKt.runBlocking(EmptyCoroutineContext.INSTANCE,
                (scope, continuation) -> server.uploadGame(game, true, continuation));
            System.out.println("PUBLISHED_GAME_ID=" + game.getGameId());
            System.exit(0);
        } catch (Throwable failure) {
            // Diagnostics may contain hidden game state: keep captured privately.
            failure.printStackTrace(System.err);
            System.exit(1);
        }
    }
}
