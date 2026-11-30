package dev.ziwenmu.worldselector;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;

/** Real temporary loopback sockets only; never starts a proxy or Minecraft. */
public final class LoopbackRelaySelfTest {
    private static final byte[] TRAILER="echo-after-client-half-close".getBytes(StandardCharsets.UTF_8);
    private static int checks;

    private static void require(boolean condition,String message) {
        if (!condition) throw new AssertionError(message);
        checks++;
    }
    private static void waitUntil(BooleanSupplier condition,String message) throws Exception {
        long end=System.nanoTime()+Duration.ofSeconds(5).toNanos();
        while (!condition.getAsBoolean() && System.nanoTime()<end) Thread.sleep(10);
        require(condition.getAsBoolean(),message);
    }
    private static Socket connect(String address,int port) throws IOException {
        Socket client=new Socket();client.connect(new InetSocketAddress(address,port),3000);client.setSoTimeout(5000);return client;
    }
    private static byte[] response(String address,int port,byte[] payload) throws Exception {
        try (Socket client=connect(address,port);ExecutorService tasks=Executors.newVirtualThreadPerTaskExecutor()) {
            Future<?> writing=tasks.submit(()-> {
                try {client.getOutputStream().write(payload);client.shutdownOutput();}
                catch (IOException failure) {throw new RuntimeException(failure);}
            });
            byte[] reply=client.getInputStream().readAllBytes();writing.get(5,TimeUnit.SECONDS);return reply;
        }
    }
    private static boolean closed(Socket client) throws IOException {
        try {return client.getInputStream().read()==-1;} catch (java.net.SocketException expected) {return true;}
    }
    private static byte[] expected(byte[] payload) {
        byte[] expected=Arrays.copyOf(payload,payload.length+TRAILER.length);
        System.arraycopy(TRAILER,0,expected,payload.length,TRAILER.length);return expected;
    }

    private static final class Echo implements AutoCloseable {
        final ServerSocket listener=new ServerSocket();
        final Set<Socket> sockets=ConcurrentHashMap.newKeySet();
        final ExecutorService tasks=Executors.newVirtualThreadPerTaskExecutor();
        Echo() throws IOException {
            listener.setReuseAddress(true);listener.bind(new InetSocketAddress("127.0.0.2",0));
            tasks.execute(()-> {
                try {
                    while (!listener.isClosed()) {
                        Socket socket=listener.accept();sockets.add(socket);
                        tasks.execute(()-> {
                            try (socket) {
                                byte[] buffer=new byte[16384];int count;
                                while ((count=socket.getInputStream().read(buffer))!=-1) socket.getOutputStream().write(buffer,0,count);
                                socket.getOutputStream().write(TRAILER);socket.shutdownOutput();
                            } catch (IOException ignored) { }
                            finally {sockets.remove(socket);}
                        });
                    }
                } catch (IOException ignored) { }
            });
        }
        InetSocketAddress target(){return new InetSocketAddress("127.0.0.2",listener.getLocalPort());}
        @Override public void close() throws IOException {
            listener.close();for (Socket socket:sockets)socket.close();tasks.shutdownNow();
        }
    }

    public static void main(String[] args) throws Exception {
        require(LoopbackRelay.MAX_CONNECTIONS==64,"production connection bound must remain 64");
        List<String> info=new ArrayList<>(),warnings=new ArrayList<>();
        for (String address:List.of("127.0.0.1","::1","0.0.0.0","::")) {
            require(LoopbackRelay.forProxy(new InetSocketAddress(address,25565),info::add,warnings::add)==null,
                    "loopback/wildcard proxy must not relay into itself");
        }
        require(info.size()==4 && warnings.isEmpty(),"already-local listeners should be informational");
        require(LoopbackRelay.forProxy(InetSocketAddress.createUnresolved("unresolved.invalid",25565),info::add,warnings::add)==null,
                "unresolved fixed targets fail without any listener");
        try (Echo echo=new Echo()) {
            int port=echo.target().getPort();byte[] payload=new byte[300000];new Random(724).nextBytes(payload);
            LoopbackRelay relay=new LoopbackRelay(echo.target(),2,warnings::add);
            require(relay.listenerAddresses().stream().allMatch(address->address.getAddress().isLoopbackAddress()),
                    "all relay listeners must be loopback only");
            require(relay.listenerAddresses().stream().anyMatch(address->address.getAddress().getAddress().length==4),
                    "IPv4 localhost listener must be available");
            require(Arrays.equals(response("127.0.0.1",port,payload),expected(payload)),"binary bytes and delayed half-close response must be preserved");
            require(Arrays.equals(response("127.0.0.1",port,new byte[0]),TRAILER),"empty half-close must retain reverse output");
            boolean ipv6=relay.listenerAddresses().stream().anyMatch(address->address.getAddress().getAddress().length==16);
            if (ipv6) require(Arrays.equals(response("::1",port,payload),expected(payload)),"IPv6 localhost must forward identical bytes to existing IPv4 target");
            else System.out.println("SKIP: IPv6 loopback listener unavailable on this host");
            waitUntil(()->relay.activeConnections()==0,"half-closed requests must release their connection slots");
            try (Socket first=connect("127.0.0.1",port);Socket second=connect("127.0.0.1",port)) {
                waitUntil(()->relay.activeConnections()==2,"concurrent connections must consume distinct bounded slots");
                try (Socket excess=connect("127.0.0.1",port)) {require(closed(excess),"excess connections must be closed without proxying");}
                relay.close();
                require(closed(first) && closed(second),"proxy shutdown must close live forwarded sockets");
            }
            waitUntil(()->relay.activeConnections()==0,"shutdown must release every active connection");
            require(relay.listenerAddresses().isEmpty(),"shutdown must release all listeners");
            relay.close();
            try (LoopbackRelay restarted=new LoopbackRelay(echo.target(),2,warnings::add)) {
                require(Arrays.equals(response("127.0.0.1",port,payload),expected(payload)),"same local game port must be reusable immediately after shutdown");
            }
            // Keep collision setup independent of sockets that have just moved
            // through Windows TCP teardown/TIME_WAIT. The original Echo still
            // owns its port, so this second ephemeral target must be distinct.
            // No relay has used the collision port before occupied binds it.
            try (Echo collisionEcho=new Echo()) {
                int collisionPort=collisionEcho.target().getPort();
                require(collisionPort!=port,"collision fixture must use a separate fresh port");
                try (ServerSocket occupied=new ServerSocket()) {
                    occupied.setReuseAddress(true);occupied.bind(new InetSocketAddress("127.0.0.1",collisionPort));
                    int before=warnings.size();
                    try (LoopbackRelay partial=new LoopbackRelay(collisionEcho.target(),2,warnings::add)) {
                        require(warnings.size()>before,"loopback bind collision must produce a warning");
                        require(!occupied.isClosed(),"bind failure must not close another process's listener");
                    }
                }
                try (LoopbackRelay afterConflict=new LoopbackRelay(collisionEcho.target(),2,warnings::add)) {
                    require(Arrays.equals(response("127.0.0.1",collisionPort,new byte[0]),TRAILER),"failed listener setup must not leak the port");
                }
            }
        }
        System.out.println("PASS: "+checks+" localhost relay socket checks; no Minecraft or production endpoints");
    }
}
