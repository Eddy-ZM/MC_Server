package dev.ziwenmu.worldselector;

import java.io.Closeable;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

/** Opaque, bounded local TCP forwarding owned by the proxy's lifecycle. */
final class LoopbackRelay implements AutoCloseable {
    static final int MAX_CONNECTIONS = 64;
    private static final int BUFFER_SIZE = 32 * 1024;
    private static final int CONNECT_TIMEOUT_MS = 5000;
    private final InetSocketAddress target;
    private final Consumer<String> warning;
    private final Semaphore capacity;
    private final Set<Connection> connections = ConcurrentHashMap.newKeySet();
    private final List<ServerSocket> listeners = new CopyOnWriteArrayList<>();
    private final AtomicBoolean open = new AtomicBoolean(true);
    private final ExecutorService workers = Executors.newThreadPerTaskExecutor(
            Thread.ofVirtual().name("world-selector-loopback-", 0).factory());

    static LoopbackRelay forProxy(InetSocketAddress bound, Consumer<String> info, Consumer<String> warning) {
        if (bound == null || bound.isUnresolved() || bound.getAddress() == null || bound.getPort() < 1) {
            warning.accept("Localhost relay unavailable: the proxy bound address is not ready");
            return null;
        }
        if (bound.getAddress().isAnyLocalAddress() || bound.getAddress().isLoopbackAddress()) {
            info.accept("Proxy already uses a loopback or wildcard listener; additional localhost relay skipped");
            return null;
        }
        LoopbackRelay relay = new LoopbackRelay(bound, MAX_CONNECTIONS, warning);
        if (!relay.listeners.isEmpty()) {
            info.accept("Localhost TCP relay ready on the existing game port; online authentication is unchanged");
        }
        return relay;
    }

    // Package access permits socket-level tests against a separate 127.0.0.2
    // endpoint. Production always obtains the target from ProxyServer itself.
    LoopbackRelay(InetSocketAddress target, int limit, Consumer<String> warning) {
        if (target == null || target.isUnresolved() || target.getAddress() == null ||
                target.getAddress().isAnyLocalAddress() || target.getPort() < 1 ||
                target.getPort() > 65535 || limit < 1 || limit > MAX_CONNECTIONS) {
            workers.shutdownNow();
            throw new IllegalArgumentException("Invalid fixed proxy target or local connection limit");
        }
        this.target = target;
        this.warning = warning;
        this.capacity = new Semaphore(limit);
        try {
            bind(InetAddress.getByAddress(new byte[] {127, 0, 0, 1}), "IPv4");
            bind(InetAddress.getByAddress(new byte[] {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1}), "IPv6");
        } catch (IOException impossible) {
            close();
            throw new IllegalStateException("Invalid literal loopback address", impossible);
        }
        if (listeners.isEmpty()) close();
    }

    private void bind(InetAddress address, String family) {
        ServerSocket listener = null;
        boolean retained = false;
        try {
            listener = new ServerSocket();
            listener.setReuseAddress(true);
            listener.bind(new InetSocketAddress(address, target.getPort()), 16);
            listeners.add(listener);
            ServerSocket accepted = listener;
            workers.execute(() -> accept(accepted));
            retained = true;
        } catch (IOException | RuntimeException failure) {
            if (listener != null) listeners.remove(listener);
            warning.accept("Localhost " + family + " listener unavailable; the existing proxy listener is unchanged");
        } finally {
            if (!retained) quietClose(listener);
        }
    }

    private void accept(ServerSocket listener) {
        try {
            while (open.get()) {
                Socket incoming = listener.accept();
                if (!open.get() || !incoming.getInetAddress().isLoopbackAddress() || !capacity.tryAcquire()) {
                    quietClose(incoming);
                    continue;
                }
                Connection connection = new Connection(incoming);
                connections.add(connection);
                if (!open.get()) {
                    connection.close();
                    continue;
                }
                try {
                    workers.execute(connection::connect);
                } catch (RuntimeException rejected) {
                    connection.close();
                }
            }
        } catch (IOException failure) {
            if (open.get()) warning.accept("A localhost relay listener stopped; the existing proxy listener is unchanged");
        } finally {
            listeners.remove(listener);
            quietClose(listener);
        }
    }

    private final class Connection implements AutoCloseable {
        private final Socket client;
        private final Socket upstream = new Socket();
        private final AtomicBoolean closed = new AtomicBoolean();
        private final AtomicInteger remaining = new AtomicInteger(2);

        Connection(Socket client) { this.client = client; }

        void connect() {
            try {
                upstream.connect(target, CONNECT_TIMEOUT_MS);
                client.setTcpNoDelay(true);
                upstream.setTcpNoDelay(true);
                if (!open.get() || closed.get()) { close(); return; }
                workers.execute(() -> pipe(client, upstream));
                pipe(upstream, client);
            } catch (IOException | RuntimeException failure) {
                close();
            }
        }

        private void pipe(Socket source, Socket destination) {
            try {
                byte[] buffer = new byte[BUFFER_SIZE];
                int count;
                while ((count = source.getInputStream().read(buffer)) != -1) {
                    destination.getOutputStream().write(buffer, 0, count);
                }
                // EOF in one direction must not discard a delayed response in
                // the other direction (Minecraft traffic remains byte exact).
                destination.shutdownOutput();
                if (remaining.decrementAndGet() == 0) close();
            } catch (IOException failure) {
                close();
            }
        }

        @Override public void close() {
            if (closed.compareAndSet(false, true)) {
                quietClose(client);
                quietClose(upstream);
                connections.remove(this);
                capacity.release();
            }
        }
    }

    int activeConnections() { return connections.size(); }

    List<InetSocketAddress> listenerAddresses() {
        List<InetSocketAddress> result = new ArrayList<>();
        for (ServerSocket listener : listeners) {
            result.add((InetSocketAddress) listener.getLocalSocketAddress());
        }
        return List.copyOf(result);
    }

    @Override public void close() {
        if (open.compareAndSet(true, false)) {
            for (ServerSocket listener : listeners) quietClose(listener);
            listeners.clear();
            for (Connection connection : connections) connection.close();
            workers.shutdownNow();
        }
    }

    private static void quietClose(Closeable resource) {
        if (resource == null) return;
        try { resource.close(); } catch (IOException ignored) { }
    }
}
