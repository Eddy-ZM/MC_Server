package dev.ziwen.mcws.client;

import io.netty.buffer.Unpooled;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.Connection;
import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraftforge.network.NetworkEvent;
import net.minecraftforge.network.NetworkRegistry;
import net.minecraftforge.network.event.EventNetworkChannel;

final class ClientBootstrap {
    private static final ResourceLocation CHANNEL=new ResourceLocation("mcws","select");
    private static final ConcurrentHashMap<Connection,ProtocolState> SESSIONS=new ConcurrentHashMap<>();
    static void init(){EventNetworkChannel channel=NetworkRegistry.newEventChannel(CHANNEL,()->"1",value->true,value->true);channel.addListener(ClientBootstrap::receive);}
    private static void receive(NetworkEvent.ServerCustomPayloadLoginEvent event){
        NetworkEvent.Context context=event.getSource().get();context.setPacketHandled(true);
        Connection connection=context.getNetworkManager();FriendlyByteBuf payload=event.getPayload();
        if(payload==null||payload.readableBytes()<1||payload.readableBytes()>16384){context.enqueueWork(()->connection.disconnect(Component.literal("存档入口响应无效。请联系管理员。")));return;}
        byte[] bytes=new byte[payload.readableBytes()];payload.getBytes(payload.readerIndex(),bytes);
        SESSIONS.keySet().removeIf(old->!old.isConnected());
        ProtocolState state=SESSIONS.computeIfAbsent(connection,key->new ProtocolState(new Host(key)));
        AtomicBoolean used=new AtomicBoolean();
        state.receive(bytes,response->{if(used.compareAndSet(false,true)&&connection.isConnected())context.getPacketDispatcher().sendPacket(CHANNEL,new FriendlyByteBuf(Unpooled.wrappedBuffer(response)));});
    }
    private static final class Host implements ProtocolState.Host {
        final Connection connection;Screen parent;SelectorScreen screen;
        Host(Connection connection){this.connection=connection;}
        public void execute(Runnable action){Minecraft.getInstance().execute(action);}
        public void changed(ProtocolState state){
            Minecraft client=Minecraft.getInstance();if(!connection.isConnected())return;
            if(client.level!=null){close("选档必须在进入世界之前完成。请联系管理员。");return;}
            if(screen==null){parent=client.screen;screen=new SelectorScreen(parent,state,connection);}
            if(client.screen!=screen)client.setScreen(screen);
        }
        public void ready(){Minecraft client=Minecraft.getInstance();if(client.screen==screen)client.setScreen(parent);}
        public void close(String reason){connection.disconnect(Component.literal(reason));Minecraft client=Minecraft.getInstance();if(client.screen==screen)client.setScreen(parent);}
    }
}
