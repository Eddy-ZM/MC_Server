package dev.ziwen.mcws.core;

import net.minecraft.launchwrapper.IClassTransformer;
import org.objectweb.asm.*;
import org.objectweb.asm.tree.*;

/** The sole patch adds a client listener after NetworkManager.channelActive. */
public final class NetworkTransformer implements IClassTransformer {
    private static final String OWNER="dev/ziwen/mcws/client/LegacyBootstrap";
    public byte[] transform(String name,String transformedName,byte[] original){
        if(original==null||!"net.minecraft.network.NetworkManager".equals(transformedName))return original;
        ClassNode type=new ClassNode(Opcodes.ASM5);new ClassReader(original).accept(type,0);int methods=0;
        for(Object item:type.methods){MethodNode method=(MethodNode)item;
            if(!"channelActive".equals(method.name)||!"(Lio/netty/channel/ChannelHandlerContext;)V".equals(method.desc))continue;
            methods++;
            for(AbstractInsnNode node=method.instructions.getFirst();node!=null;node=node.getNext())if(node instanceof MethodInsnNode){MethodInsnNode call=(MethodInsnNode)node;if(OWNER.equals(call.owner)&&"install".equals(call.name)&&"(Ljava/lang/Object;)V".equals(call.desc))return original;}
            for(AbstractInsnNode node=method.instructions.getFirst();node!=null;node=node.getNext())if(node.getOpcode()==Opcodes.RETURN){
                InsnList hook=new InsnList();hook.add(new VarInsnNode(Opcodes.ALOAD,0));hook.add(new MethodInsnNode(Opcodes.INVOKESTATIC,OWNER,"install","(Ljava/lang/Object;)V",false));method.instructions.insertBefore(node,hook);
            }
        }
        if(methods!=1)throw new IllegalStateException("Cannot safely install MCWS client login listener");
        ClassWriter writer=new ClassWriter(ClassWriter.COMPUTE_MAXS);type.accept(writer);return writer.toByteArray();
    }
}
