package dev.ziwenmu.worldselector;

import com.velocitypowered.api.network.ProtocolVersion;
import com.velocitypowered.api.proxy.Player;
import com.velocitypowered.api.proxy.messages.MinecraftChannelIdentifier;
import com.velocitypowered.proxy.connection.MinecraftConnection;
import com.velocitypowered.proxy.connection.client.ConnectedPlayer;
import com.velocitypowered.proxy.protocol.StateRegistry;
import io.netty.channel.Channel;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/** Premium LOGIN queries, or an isolated pre-JoinGame legacy payload adapter. */
final class PrejoinWire implements PrejoinSession.Wire {
    private static final MinecraftChannelIdentifier IDENTIFIER = MinecraftChannelIdentifier.from(PrejoinProtocol.CHANNEL);
    private final Player player;
    private final MinecraftConnection connection;
    private final Channel channel;
    private final boolean modern;
    private final AtomicBoolean closed = new AtomicBoolean();
    private LegacyPrejoinHandler handler;
    private OwnedLoginHandler loginHandler;
    private String handlerName;

    PrejoinWire(Player player) {
        if (!(player instanceof ConnectedPlayer connected)) throw new IllegalStateException("Unsupported proxy connection implementation");
        this.player = player; this.connection = connected.getConnection(); this.channel = connection.getChannel();
        this.modern=!player.getProtocolVersion().lessThan(ProtocolVersion.MINECRAFT_1_13);
        if(!player.isOnlineMode())throw new IllegalStateException("Premium identity is required");
        if (channel.pipeline().context(connection) == null || !channel.isActive()) throw new IllegalStateException("Proxy channel is not available");
    }

    CompletableFuture<Void> start(PrejoinSession session) {
        return onLoop(() -> {
            if (closed.get()) throw new IllegalStateException();
            var context = channel.pipeline().context(connection);
            if (context == null) throw new IllegalStateException("Pinned proxy handler is unavailable");
            handlerName = "mcws-prejoin-" + session.nonce();
            if (modern) {
                if (connection.getState() != StateRegistry.LOGIN) throw new IllegalStateException("Login phase already ended");
                loginHandler=new OwnedLoginHandler(session::close);
                channel.pipeline().addBefore(context.name(),handlerName,loginHandler);
            } else {
                if (connection.getState() != StateRegistry.PLAY) throw new IllegalStateException("Legacy login phase is not ready");
                handler = new LegacyPrejoinHandler(session::legacyReply, session::close);
                channel.pipeline().addBefore(context.name(), handlerName, handler);
            }
            // Modern LoginEvent remains pending until ready. This owned LOGIN
            // adapter receives native responses while AuthSessionHandler waits.
            session.start();
        });
    }

    private CompletableFuture<Void> onLoop(Runnable action) {
        CompletableFuture<Void> result = new CompletableFuture<>();
        Runnable invoke = () -> {
            try { action.run(); result.complete(null); }
            catch (Throwable error) { result.completeExceptionally(error); }
        };
        try {
            if (channel.eventLoop().inEventLoop()) invoke.run(); else channel.eventLoop().execute(invoke);
        } catch (RuntimeException unavailable) { result.completeExceptionally(unavailable); }
        return result;
    }

    @Override public boolean modern() { return modern; }

    @Override public void send(byte[] message, Consumer<byte[]> reply) {
        if (closed.get() || message.length > PrejoinProtocol.MAX_PAYLOAD) throw new IllegalStateException();
        onLoop(() -> {
            if (closed.get()) return;
            if (modern) connection.write(loginHandler.query(message,reply));
            else if (!player.sendPluginMessage(IDENTIFIER, message)) throw new IllegalStateException();
        }).exceptionally(error -> { if (!closed.get()) reply.accept(null); return null; });
    }

    @Override public void close() {
        if (!closed.compareAndSet(false, true)) return;
        onLoop(() -> {
            if(loginHandler!=null)loginHandler.close();
            Object owned=modern?loginHandler:handler;
            if (handlerName != null && channel.pipeline().get(handlerName) == owned) channel.pipeline().remove(handlerName);
        });
    }
}
