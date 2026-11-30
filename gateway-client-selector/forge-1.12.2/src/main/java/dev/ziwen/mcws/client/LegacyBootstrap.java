package dev.ziwen.mcws.client;

import io.netty.buffer.ByteBuf;
import io.netty.buffer.Unpooled;
import io.netty.channel.*;
import java.lang.reflect.*;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicBoolean;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiScreen;

public final class LegacyBootstrap {
    private static final ConcurrentLinkedQueue<Runnable> TASKS=new ConcurrentLinkedQueue<Runnable>();
    private static final String HANDLER="mcws_pre_world_selector",CHANNEL="mcws:select";
    private static final String INCOMING="net.minecraft.network.play.server.SPacketCustomPayload";
    private static final String OUTGOING="net.minecraft.network.play.client.CPacketCustomPayload";
    public static void tick(){for(int i=0;i<128;i++){Runnable task=TASKS.poll();if(task==null)break;task.run();}}
    public static void install(Object manager){
        try{
            Channel channel=null;for(Field field:manager.getClass().getDeclaredFields())if(Channel.class.isAssignableFrom(field.getType())){field.setAccessible(true);channel=(Channel)field.get(manager);if(channel!=null)break;}
            if(channel==null||channel.pipeline().get(HANDLER)!=null)return;
            channel.pipeline().addBefore(channel.pipeline().get("fml:packet_handler")!=null?"fml:packet_handler":"packet_handler",HANDLER,new Receiver(manager,channel));
        }catch(Exception error){System.err.println("[MCWS] Pre-world listener could not be installed; this connection cannot use world selection.");}
    }
    private static Object field(Object value,Class<?> type)throws Exception{
        for(Field field:value.getClass().getDeclaredFields())if(!Modifier.isStatic(field.getModifiers())&&type.isAssignableFrom(field.getType())){field.setAccessible(true);return field.get(value);}return null;
    }
    private static Class<?> load(String name)throws Exception{return Class.forName(name,true,LegacyBootstrap.class.getClassLoader());}
    private static void send(final Channel channel,final byte[] bytes){
        if(bytes.length>16384){channel.close();return;}
        channel.eventLoop().execute(new Runnable(){public void run(){ByteBuf buffer=null;try{
            buffer=Unpooled.wrappedBuffer(bytes);Class<?> packetBuffer=load("net.minecraft.network.PacketBuffer");Object data=packetBuffer.getConstructor(ByteBuf.class).newInstance(buffer);
            Object packet=load(OUTGOING).getConstructor(String.class,packetBuffer).newInstance(CHANNEL,data);
            final ByteBuf owned=buffer;channel.writeAndFlush(packet).addListener(new ChannelFutureListener(){public void operationComplete(ChannelFuture future){if(owned.refCnt()>0)owned.release();if(!future.isSuccess())channel.close();}});
        }catch(Exception error){if(buffer!=null&&buffer.refCnt()>0)buffer.release();channel.close();}}});
    }
    private static final class Receiver extends ChannelInboundHandlerAdapter {
        final Channel channel;final ProtocolState state;
        Receiver(Object manager,Channel channel){this.channel=channel;this.state=new ProtocolState(new Host(manager,channel));}
        public void channelRead(ChannelHandlerContext context,Object packet)throws Exception{
            if(!INCOMING.equals(packet.getClass().getName())||!CHANNEL.equals(field(packet,String.class))){context.fireChannelRead(packet);return;}
            ByteBuf payload=(ByteBuf)field(packet,ByteBuf.class);
            try{
                byte[] bytes=null;if(payload!=null&&payload.readableBytes()>0&&payload.readableBytes()<=16384){bytes=new byte[payload.readableBytes()];payload.getBytes(payload.readerIndex(),bytes);}
                final AtomicBoolean once=new AtomicBoolean();state.receive(bytes,new ProtocolState.Reply(){public void send(byte[] answer){if(once.compareAndSet(false,true)&&channel.isActive())LegacyBootstrap.send(channel,answer);}});
            }finally{if(payload!=null&&payload.refCnt()>0)payload.release();}
        }
    }
    private static final class Host implements ProtocolState.Host {
        final Object manager;final Channel channel;GuiScreen parent;SelectorScreen screen;
        Host(Object manager,Channel channel){this.manager=manager;this.channel=channel;}
        public void execute(Runnable action){if(TASKS.size()>128){channel.close();return;}TASKS.add(action);}
        public void changed(ProtocolState state){
            if(!channel.isActive())return;Minecraft client=Minecraft.func_71410_x();
            try{for(Field field:client.getClass().getDeclaredFields())if(field.getName().equals("field_71441_e")||field.getName().equals("world")||field.getName().equals("theWorld")){field.setAccessible(true);if(field.get(client)!=null){close("选档必须在进入世界之前完成。请联系管理员。");return;}}}catch(Exception error){close("无法确认客户端登录状态。请联系管理员。");return;}
            if(screen==null){parent=client.field_71462_r;screen=new SelectorScreen(parent,state);}
            if(client.field_71462_r!=screen)client.func_147108_a(screen);
        }
        public void ready(){Minecraft client=Minecraft.func_71410_x();if(client.field_71462_r==screen)client.func_147108_a(parent);}
        public void close(String reason){
            try{Object text=load("net.minecraft.util.text.TextComponentString").getConstructor(String.class).newInstance(reason);boolean closed=false;for(Method method:manager.getClass().getDeclaredMethods())if((method.getName().equals("func_150718_a")||method.getName().equals("closeChannel"))&&method.getParameterTypes().length==1&&method.getParameterTypes()[0].isInstance(text)){method.setAccessible(true);method.invoke(manager,text);closed=true;break;}if(!closed)channel.close();}catch(Exception error){channel.close();}
            Minecraft client=Minecraft.func_71410_x();if(client.field_71462_r==screen)client.func_147108_a(parent);
        }
    }
}
