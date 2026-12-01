package dev.ziwenmu.worldselector;

import com.google.gson.*;
import com.google.inject.Inject;
import com.velocitypowered.api.command.SimpleCommand;
import com.velocitypowered.api.event.EventTask;
import com.velocitypowered.api.event.PostOrder;
import com.velocitypowered.api.event.Subscribe;
import com.velocitypowered.api.event.ResultedEvent.ComponentResult;
import com.velocitypowered.api.event.connection.DisconnectEvent;
import com.velocitypowered.api.event.connection.LoginEvent;
import com.velocitypowered.api.event.connection.PostLoginEvent;
import com.velocitypowered.api.event.player.PlayerChooseInitialServerEvent;
import com.velocitypowered.api.event.player.ServerConnectedEvent;
import com.velocitypowered.api.event.player.ServerPreConnectEvent;
import com.velocitypowered.api.event.proxy.ProxyInitializeEvent;
import com.velocitypowered.api.event.proxy.ProxyShutdownEvent;
import com.velocitypowered.api.plugin.Plugin;
import com.velocitypowered.api.plugin.annotation.DataDirectory;
import com.velocitypowered.api.proxy.Player;
import com.velocitypowered.api.proxy.ProxyServer;
import com.velocitypowered.api.network.ProtocolVersion;
import com.velocitypowered.api.proxy.server.RegisteredServer;
import net.kyori.adventure.text.Component;
import net.kyori.adventure.text.event.ClickEvent;
import net.kyori.adventure.text.format.NamedTextColor;
import org.slf4j.Logger;

import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;
import java.io.InputStream;
import java.net.URI;
import java.net.http.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.*;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Pattern;

@Plugin(id="world-selector", name="Minecraft World Selector", version="1.1.1", authors={"Ziwen Mu"})
public final class WorldSelector {
    private static final Pattern GROUP = Pattern.compile("[a-z0-9-]{1,40}");
    private static final Pattern WORLD = Pattern.compile("[1-9][0-9]{0,8}");
    private static final Pattern SERVER = Pattern.compile("lobby|world-[1-9][0-9]{0,8}");
    private static final Gson JSON = new Gson();
    private final ProxyServer proxy;
    private final Logger logger;
    private final Path directory;
    private final SecureRandom random = new SecureRandom();
    private final AtomicLong tokens = new AtomicLong();
    private final ConcurrentMap<UUID, Long> joining = new ConcurrentHashMap<>();
    private final ConcurrentMap<UUID, Player> authorized = new ConcurrentHashMap<>();
    private record Selecting(Player player,PrejoinSession session,PrejoinWire wire) { }
    private final ConcurrentMap<UUID,Selecting> selections = new ConcurrentHashMap<>();
    private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(2, task -> {
        Thread thread = new Thread(task,"world-selector-control"); thread.setDaemon(true); return thread;
    });
    private HttpClient http;
    private URI endpoint;
    private String group, secret, lobby;
    private int requestTimeout = 10, startTimeout = 180;
    private volatile boolean ready;
    private volatile LoopbackRelay loopbackRelay;
    private boolean prejoinEnabled=true;

    @Inject public WorldSelector(ProxyServer proxy, Logger logger, @DataDirectory Path directory) {
        this.proxy=proxy; this.logger=logger; this.directory=directory;
    }

    @Subscribe public void initialize(ProxyInitializeEvent event) {
        try {
            Path config=directory.resolve("config.json");
            if (Files.isSymbolicLink(config) || !config.toRealPath().equals(config.toAbsolutePath().normalize()) || Files.size(config)>65536)
                throw new IllegalArgumentException();
            JsonObject value=JsonParser.parseString(Files.readString(config,StandardCharsets.UTF_8)).getAsJsonObject();
            if (value.get("schema").getAsInt()!=1) throw new IllegalArgumentException();
            group=value.get("group_id").getAsString();secret=value.get("shared_secret").getAsString();
            endpoint=URI.create(value.get("endpoint_base").getAsString());lobby=value.get("lobby_server").getAsString();
            if (!GROUP.matcher(group).matches() || !secret.matches("[a-f0-9]{64}") || !"lobby".equals(lobby) ||
                    !"https".equals(endpoint.getScheme()) || !"127.0.0.1".equals(endpoint.getHost()) ||
                    endpoint.getPort()<1024 || endpoint.getPort()>65535 || endpoint.getRawUserInfo()!=null || endpoint.getRawQuery()!=null ||
                    endpoint.getRawFragment()!=null || !(endpoint.getPath().isEmpty() || "/".equals(endpoint.getPath())))
                throw new IllegalArgumentException();
            if (value.has("request_timeout_seconds")) requestTimeout=value.get("request_timeout_seconds").getAsInt();
            if (value.has("start_timeout_seconds")) startTimeout=value.get("start_timeout_seconds").getAsInt();
            if (value.has("prejoin_enabled")) {
                if (!value.get("prejoin_enabled").isJsonPrimitive() || !value.getAsJsonPrimitive("prejoin_enabled").isBoolean()) throw new IllegalArgumentException();
                prejoinEnabled=value.get("prejoin_enabled").getAsBoolean();
            }
            if (requestTimeout<2 || requestTimeout>30 || startTimeout<10 || startTimeout>600) throw new IllegalArgumentException();
            Path certificate=Path.of(value.get("certificate_path").getAsString());
            if (!certificate.isAbsolute() || Files.isSymbolicLink(certificate) || Files.size(certificate)>1048576 ||
                    !certificate.toRealPath().equals(certificate.normalize())) throw new IllegalArgumentException();
            KeyStore trusted=KeyStore.getInstance(KeyStore.getDefaultType());trusted.load(null,null);
            try (InputStream input=Files.newInputStream(certificate)) {
                int index=0;
                for (var cert:CertificateFactory.getInstance("X.509").generateCertificates(input)) {
                    ((X509Certificate)cert).checkValidity();trusted.setCertificateEntry("panel-"+(index++),cert);
                }
                if (index==0) throw new IllegalArgumentException();
            }
            TrustManagerFactory factory=TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());factory.init(trusted);
            SSLContext ssl=SSLContext.getInstance("TLS");ssl.init(null,factory.getTrustManagers(),random);
            http=HttpClient.newBuilder().sslContext(ssl).connectTimeout(Duration.ofSeconds(requestTimeout))
                    .followRedirects(HttpClient.Redirect.NEVER).executor(scheduler).build();
            ready=true;
            proxy.getCommandManager().register(proxy.getCommandManager().metaBuilder("worlds").plugin(this).build(),new MenuCommand());
            scheduler.scheduleWithFixedDelay(this::heartbeat,0,5,TimeUnit.SECONDS);
            logger.info("World selector initialized; authenticated local controller required");
            try {
                loopbackRelay=LoopbackRelay.forProxy(proxy.getBoundAddress(),logger::info,logger::warn);
            } catch (RuntimeException unavailable) {
                logger.warn("Localhost relay unavailable; the existing proxy listener is unchanged");
            }
        } catch (Exception ignored) {
            ready=false;logger.error("World selector is disabled: invalid private configuration or pinned certificate");
        }
    }

    private JsonObject identity(Player player) {
        if (!player.isOnlineMode() || !player.getUsername().matches("[A-Za-z0-9_]{1,16}")) throw new IllegalArgumentException();
        JsonObject body=new JsonObject();body.addProperty("uuid",player.getUniqueId().toString());body.addProperty("name",player.getUsername());return body;
    }
    private record Reply(int status,JsonObject json) {}
    private CompletableFuture<Reply> request(String action,JsonObject object) {
        if (!ready) return CompletableFuture.failedFuture(new IllegalStateException());
        try {
            byte[] body=JSON.toJson(object).getBytes(StandardCharsets.UTF_8);
            if (body.length>65536) throw new IllegalArgumentException();
            String path="/api/gateway-control/"+group+"/"+action;
            String time=Long.toString(System.currentTimeMillis()/1000);
            byte[] nonceBytes=new byte[16];random.nextBytes(nonceBytes);String nonce=HexFormat.of().formatHex(nonceBytes);
            String signature=ControlProtocol.signature(secret,path,time,nonce,body);
            HttpRequest request=HttpRequest.newBuilder(endpoint.resolve(path)).timeout(Duration.ofSeconds(requestTimeout))
                    .header("Content-Type","application/json; charset=utf-8").header("Origin","https://"+endpoint.getRawAuthority())
                    .header("X-MC-Gateway-Time",time).header("X-MC-Gateway-Nonce",nonce)
                    .header("X-MC-Gateway-Signature",signature).POST(HttpRequest.BodyPublishers.ofByteArray(body)).build();
            return http.sendAsync(request,HttpResponse.BodyHandlers.ofInputStream()).thenApply(response -> {
                try (InputStream input=response.body()) {
                    if (!response.headers().firstValue("Content-Type").orElse("").toLowerCase(Locale.ROOT).startsWith("application/json")) throw new IllegalStateException();
                    byte[] raw=input.readNBytes(1048577);if (raw.length>1048576) throw new IllegalStateException();
                    JsonObject payload=JsonParser.parseString(new String(raw,StandardCharsets.UTF_8)).getAsJsonObject();
                    if (response.statusCode()!=200 && response.statusCode()!=202) {
                        logger.warn("Local controller action {} refused with HTTP {}",action,response.statusCode());
                        throw ControllerFailure.fromHttp(action,response.statusCode(),payload);
                    }
                    return new Reply(response.statusCode(),payload);
                } catch (ControllerFailure failure) { throw new CompletionException(failure); }
                catch (Exception exception) { throw new CompletionException(new IllegalStateException("Local controller unavailable")); }
            });
        } catch (Exception ignored) { return CompletableFuture.failedFuture(new IllegalStateException()); }
    }

    @Subscribe(order=PostOrder.LAST) public EventTask login(LoginEvent event) {
        Player player=event.getPlayer();
        if (!ready || !player.isOnlineMode()) { event.setResult(ComponentResult.denied(Component.text("入口暂未就绪或正版身份未验证")));return null; }
        return EventTask.resumeWhenComplete(request("catalog",identity(player)).thenCompose(reply -> {
            if (!strictBoolean(reply.json(),"allowed") || !player.isActive()) {
                event.setResult(ComponentResult.denied(Component.text("暂无法验证存档访问权限，请稍后重试")));
                return CompletableFuture.<Void>completedFuture(null);
            }
            Player existing=authorized.putIfAbsent(player.getUniqueId(),player);
            if (existing!=null && existing!=player) {
                if (existing.isActive() || !authorized.replace(player.getUniqueId(),existing,player)) {
                    event.setResult(ComponentResult.denied(Component.text("此账号已有连接，请先退出后重试")));
                    return CompletableFuture.<Void>completedFuture(null);
                }
            }
            if (!prejoinEnabled) return CompletableFuture.<Void>completedFuture(null);
            if (selections.size()>=256 && !selections.containsKey(player.getUniqueId())) {
                event.setResult(ComponentResult.denied(Component.text("选档入口连接已满，请稍后再试")));
                authorized.remove(player.getUniqueId(),player);return CompletableFuture.<Void>completedFuture(null);
            }
            try {
                Selecting state=createSelection(player,reply.json());
                Selecting old=selections.put(player.getUniqueId(),state);
                if (old!=null && old.player()!=player) old.session().close();
                if (state.wire().modern()) return state.wire().start(state.session()).thenCompose(ignored->state.session().selection().thenApply(name->null));
                return CompletableFuture.<Void>completedFuture(null);
            } catch (RuntimeException invalid) {
                event.setResult(ComponentResult.denied(Component.text("连接前选档适配暂不可用，请更新客户端或联系管理员")));
                authorized.remove(player.getUniqueId(),player);
                return CompletableFuture.<Void>completedFuture(null);
            }
        }).exceptionally(error -> {
            event.setResult(ComponentResult.denied(Component.text(PrejoinSession.failureMessage(error,PrejoinSession.CONTROLLER_UNAVAILABLE))));
            Selecting state=selections.get(player.getUniqueId());
            if (state!=null && state.player()==player && selections.remove(player.getUniqueId(),state)) state.session().close();
            authorized.remove(player.getUniqueId(),player);return null;
        }));
    }

    private static boolean strictBoolean(JsonObject object,String key) {
        return object.has(key) && object.get(key).isJsonPrimitive() && object.getAsJsonPrimitive(key).isBoolean() && object.get(key).getAsBoolean();
    }

    private Selecting createSelection(Player player,JsonObject catalog) {
        if (!catalog.has("worlds") || !catalog.get("worlds").isJsonArray() || catalog.getAsJsonArray("worlds").size()>256) throw new IllegalArgumentException();
        List<PrejoinProtocol.World> worlds=new ArrayList<>();
        for (JsonElement element:catalog.getAsJsonArray("worlds")) {
            JsonObject world=element.getAsJsonObject();
            if (!world.has("id") || !world.getAsJsonPrimitive("id").isString() || !world.has("name") || !world.getAsJsonPrimitive("name").isString() ||
                    !world.has("available") || !world.getAsJsonPrimitive("available").isBoolean()) throw new IllegalArgumentException();
            String id=world.get("id").getAsString();
            if (!PrejoinProtocol.worldId(id)) throw new IllegalArgumentException();
            worlds.add(new PrejoinProtocol.World(id,PrejoinProtocol.name(world.get("name").getAsString()),world.get("available").getAsBoolean()));
        }
        PrejoinWire wire=new PrejoinWire(player);
        byte[] randomNonce=new byte[16];random.nextBytes(randomNonce);
        PrejoinSession.Controller controller=new PrejoinSession.Controller() {
            @Override public CompletionStage<PrejoinSession.Ensure> ensure(String world) {
                JsonObject body=identity(player);body.addProperty("world_id",world);
                return request("ensure",body).thenApply(reply -> {
                    JsonObject data=reply.json();
                    if (!data.has("ready") || !data.getAsJsonPrimitive("ready").isBoolean()) throw new IllegalStateException();
                    if (data.get("ready").getAsBoolean()) return new PrejoinSession.Ensure(true,data.get("server_name").getAsString());
                    if (reply.status()!=202) throw new IllegalStateException();
                    return new PrejoinSession.Ensure(false,null);
                });
            }
            @Override public CompletionStage<Boolean> authorize(String server) {
                JsonObject body=identity(player);body.addProperty("server_name",server);
                return request("authorize",body).thenApply(reply->strictBoolean(reply.json(),"allowed"));
            }
        };
        PrejoinSession session=new PrejoinSession(HexFormat.of().formatHex(randomNonce),worlds,wire,controller,scheduler,
                ()->ready && player.isActive() && authorized.get(player.getUniqueId())==player,System::nanoTime,
                // Modern LOGIN is completed/denied by the one LoginEvent future.
                // A direct disconnect here races that future and masks its reason.
                message->{if(!wire.modern() && player.isActive())player.disconnect(Component.text(message));});
        return new Selecting(player,session,wire);
    }

    @Subscribe(order=PostOrder.LAST) public EventTask postlogin(PostLoginEvent event) {
        if (!prejoinEnabled || !event.getPlayer().getProtocolVersion().lessThan(ProtocolVersion.MINECRAFT_1_13)) return null;
        Selecting state=selections.get(event.getPlayer().getUniqueId());
        if (state==null || state.player()!=event.getPlayer()) {event.getPlayer().disconnect(Component.text(PrejoinSession.UPDATE_CLIENT));return null;}
        return EventTask.resumeWhenComplete(state.wire().start(state.session()).exceptionally(error->{state.session().fail("旧版客户端选档连接暂不可用，请更新客户端后重新连接");return null;}));
    }

    @Subscribe(order=PostOrder.LAST) public EventTask initial(PlayerChooseInitialServerEvent event) {
        Player player=event.getPlayer();
        if (prejoinEnabled) {
            event.setInitialServer(null);
            Selecting state=selections.get(player.getUniqueId());
            if (!ready || authorized.get(player.getUniqueId())!=player || state==null || state.player()!=player) {
                player.disconnect(Component.text("连接前选档未完成，请更新客户端后重新连接"));return null;
            }
            return EventTask.resumeWhenComplete(state.session().selection().handle((name,error)-> {
                if (error!=null || !ready || !player.isActive() || authorized.get(player.getUniqueId())!=player) return null;
                Optional<RegisteredServer> target=proxy.getServer(name);
                if (!name.matches("world-[1-9][0-9]{0,8}") || target.isEmpty()) player.disconnect(Component.text("所选存档连接配置尚未就绪，请联系管理员"));
                else event.setInitialServer(target.get());
                return null;
            }));
        }
        if (!ready || authorized.get(player.getUniqueId())!=player || !player.isOnlineMode()) {
            player.disconnect(Component.text("正版验证或存档权限未完成"));return null;
        }
        Optional<RegisteredServer> server=proxy.getServer(lobby);
        if (server.isEmpty()) {player.disconnect(Component.text("存档选择大厅尚未就绪"));return null;}
        event.setInitialServer(server.get());
        return null;
    }

    @Subscribe(order=PostOrder.LAST) public EventTask preconnect(ServerPreConnectEvent event) {
        Player player=event.getPlayer();
        RegisteredServer target=event.getResult().getServer().orElse(null);
        String server=target==null?"":target.getServerInfo().getName();
        if (!ready || !player.isOnlineMode() || authorized.get(player.getUniqueId())!=player || !SERVER.matcher(server).matches() ||
                (prejoinEnabled && "lobby".equals(server))) {
            event.setResult(ServerPreConnectEvent.ServerResult.denied());return null;
        }
        // Deny before starting asynchronous I/O. Exceptions and malformed
        // responses must never leave Velocity's default allow result in place.
        event.setResult(ServerPreConnectEvent.ServerResult.denied());
        JsonObject body=identity(player);body.addProperty("server_name",server);
        return EventTask.resumeWhenComplete(request("authorize",body).handle((reply,error) -> {
            if (error!=null || !reply.json().has("allowed") || !reply.json().get("allowed").isJsonPrimitive() ||
                    !reply.json().getAsJsonPrimitive("allowed").isBoolean() || !reply.json().get("allowed").getAsBoolean()) {
                player.sendMessage(Component.text("无法进入该存档：未授权或入口暂不可用",NamedTextColor.RED));
            } else if (player.isActive() && authorized.get(player.getUniqueId())==player) event.setResult(ServerPreConnectEvent.ServerResult.allowed(target));
            return null;
        }));
    }

    @Subscribe public void connected(ServerConnectedEvent event) {
        if (!prejoinEnabled && lobby.equals(event.getServer().getServerInfo().getName())) menu(event.getPlayer());
    }
    @Subscribe public void disconnected(DisconnectEvent event) {
        if (authorized.remove(event.getPlayer().getUniqueId(),event.getPlayer())) joining.remove(event.getPlayer().getUniqueId());
        Selecting state=selections.get(event.getPlayer().getUniqueId());
        if (state!=null && state.player()==event.getPlayer() && selections.remove(event.getPlayer().getUniqueId(),state)) state.session().close();
    }
    @Subscribe public void shutdown(ProxyShutdownEvent event) {
        ready=false;
        for (Selecting state:selections.values()) state.session().close();
        selections.clear();
        LoopbackRelay relay=loopbackRelay;
        if (relay!=null) relay.close();
        scheduler.shutdownNow();
    }

    private void menu(Player player) {
        if (!ready || !player.isActive() || authorized.get(player.getUniqueId())!=player) return;
        request("catalog",identity(player)).whenComplete((reply,error)-> {
            if (!player.isActive()) return;
            if (error!=null) {player.sendMessage(Component.text("存档列表暂不可用，请稍后输入 /worlds",NamedTextColor.RED));return;}
            try {
                if (!reply.json().get("allowed").getAsBoolean()) {player.disconnect(Component.text("存档访问权限已撤销"));return;}
                JsonArray worlds=reply.json().getAsJsonArray("worlds");if (worlds.size()>256) throw new IllegalArgumentException();
                player.sendMessage(Component.text("━━ 请选择世界存档 ━━",NamedTextColor.GOLD));
                for (JsonElement element:worlds) {
                    JsonObject world=element.getAsJsonObject();String id=world.get("id").getAsString();
                    if (!WORLD.matcher(id).matches()) continue;
                    String name=world.get("name").getAsString();if (name.length()>160) name=name.substring(0,160);
                    boolean available=world.get("available").getAsBoolean();
                    Component label=Component.text("存档 #"+id+" · "+name+(available?"  [点击进入]":"  [暂不可用]"),available?NamedTextColor.GREEN:NamedTextColor.GRAY);
                    if (available) label=label.clickEvent(ClickEvent.runCommand("/worlds join "+id));
                    player.sendMessage(label);
                }
                player.sendMessage(Component.text("随时输入 /worlds 重新选择；不同存档进度独立。",NamedTextColor.GRAY));
            } catch (Exception ignored) { player.sendMessage(Component.text("存档列表格式异常，请联系管理员",NamedTextColor.RED)); }
        });
    }

    private void join(Player player,String world) {
        if (!ready || !WORLD.matcher(world).matches() || authorized.get(player.getUniqueId())!=player) return;
        long token=tokens.incrementAndGet();
        if (joining.putIfAbsent(player.getUniqueId(),token)!=null) {player.sendMessage(Component.text("已有存档连接正在准备，请稍候"));return;}
        player.sendMessage(Component.text("正在准备存档 #"+world+"，首次开服可能需要几分钟…",NamedTextColor.YELLOW));
        ensure(player,world,token,System.nanoTime()+TimeUnit.SECONDS.toNanos(startTimeout));
    }
    private void ensure(Player player,String world,long token,long deadline) {
        if (!player.isActive()) {joining.remove(player.getUniqueId(),token);return;}
        if (!Objects.equals(joining.get(player.getUniqueId()),token)) return;
        if (System.nanoTime()>=deadline) {finish(player,token,"存档启动仍未完成，请稍后重新选择");return;}
        JsonObject body=identity(player);body.addProperty("world_id",world);
        request("ensure",body).whenComplete((reply,error)-> {
            if (!player.isActive() || !Objects.equals(joining.get(player.getUniqueId()),token)) return;
            if (error!=null) {finish(player,token,"存档暂时无法启动，请稍后重新选择");return;}
            try {
                if (reply.json().has("ready") && reply.json().get("ready").getAsBoolean()) {
                    String target=reply.json().get("server_name").getAsString();
                    if (!("world-"+world).equals(target)) throw new IllegalArgumentException();
                    RegisteredServer server=proxy.getServer(target).orElseThrow();
                    player.createConnectionRequest(server).connect().whenComplete((result,failure)-> {
                        joining.remove(player.getUniqueId(),token);
                        if (player.isActive() && (failure!=null || !result.isSuccessful())) player.sendMessage(Component.text("连接存档失败，请输入 /worlds 重试",NamedTextColor.RED));
                    });
                } else if (reply.status()==202) scheduler.schedule(()->ensure(player,world,token,deadline),2,TimeUnit.SECONDS);
                else finish(player,token,"存档尚不可用，请稍后重新选择");
            } catch (Exception ignored) {finish(player,token,"存档连接信息无效，请联系管理员");}
        });
    }
    private void finish(Player player,long token,String message) {
        joining.remove(player.getUniqueId(),token);if (player.isActive()) player.sendMessage(Component.text(message,NamedTextColor.RED));
    }

    private void heartbeat() {
        if (!ready) return;
        Collection<Player> all=proxy.getAllPlayers();
        if (all.size()>256) {logger.warn("World selector heartbeat withheld: player capacity exceeded");return;}
        Map<UUID,JsonObject> combined=new LinkedHashMap<>();
        for (Player player:all) {
            if (!player.isOnlineMode() || player.getCurrentServer().isEmpty()) continue;
            JsonObject item=identity(player);item.addProperty("server_name",player.getCurrentServer().get().getServerInfo().getName());combined.put(player.getUniqueId(),item);
        }
        for (Selecting state:selections.values()) {
            Player player=state.player();
            if ((!state.session().pending() && player.getCurrentServer().isPresent()) || !player.isActive() || !player.isOnlineMode() || authorized.get(player.getUniqueId())!=player) continue;
            JsonObject item=identity(player);item.addProperty("server_name","pending-selection");combined.putIfAbsent(player.getUniqueId(),item);
        }
        if (combined.size()>256) {logger.warn("World selector heartbeat withheld: total connection capacity exceeded");return;}
        JsonArray players=new JsonArray();for(JsonObject item:combined.values())players.add(item);
        JsonObject body=new JsonObject();body.add("players",players);
        request("heartbeat",body).thenAccept(reply -> {
            JsonElement stop=reply.json().get("stop_proxy");
            if (stop!=null && stop.isJsonPrimitive() && stop.getAsJsonPrimitive().isBoolean() &&
                    stop.getAsBoolean() && proxy.getPlayerCount()==0 && !pendingPremiumConnection()) {
                ready=false;
                proxy.shutdown(Component.text("服务器已保存并关闭"));
            }
        }).exceptionally(error->null);
    }

    private boolean pendingPremiumConnection() {
        for (Selecting state:selections.values()) {
            Player player=state.player();
            if (player.isActive() && player.isOnlineMode() && authorized.get(player.getUniqueId())==player &&
                    (state.session().pending() || player.getCurrentServer().isEmpty())) return true;
        }
        return false;
    }

    private final class MenuCommand implements SimpleCommand {
        @Override public void execute(Invocation invocation) {
            if (!(invocation.source() instanceof Player player)) {invocation.source().sendMessage(Component.text("此命令供游戏内玩家选择存档"));return;}
            if (invocation.arguments().length==0 || (invocation.arguments().length==1 && "list".equalsIgnoreCase(invocation.arguments()[0]))) menu(player);
            else if (invocation.arguments().length==2 && "join".equalsIgnoreCase(invocation.arguments()[0]) && WORLD.matcher(invocation.arguments()[1]).matches()) join(player,invocation.arguments()[1]);
            else player.sendMessage(Component.text("用法：/worlds 或 /worlds join <存档编号>"));
        }
    }
}
