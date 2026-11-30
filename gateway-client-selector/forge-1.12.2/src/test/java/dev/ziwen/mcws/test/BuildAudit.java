package dev.ziwen.mcws.test;

import dev.ziwen.mcws.core.NetworkTransformer;
import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.zip.*;
import org.objectweb.asm.*;
import org.objectweb.asm.commons.Remapper;
import org.objectweb.asm.tree.*;
import org.objectweb.asm.util.CheckClassAdapter;

/** Checks compile-only signatures against the actual official client and Forge SRG map. */
public final class BuildAudit {
    static Map<String,String> names=new HashMap<String,String>(), reverse=new HashMap<String,String>(), fields=new HashMap<String,String>(), methods=new HashMap<String,String>();
    static ZipFile client;static int checks;
    static void check(boolean value,String message){if(!value)throw new AssertionError(message);checks++;}
    static final Remapper REMAP=new Remapper(){public String map(String value){String mapped=names.get(value);return mapped==null?value:mapped;}};
    static byte[] bytes(ZipFile zip,String name)throws Exception{ZipEntry entry=zip.getEntry(name);if(entry==null)throw new AssertionError("Missing official class "+name);InputStream in=zip.getInputStream(entry);ByteArrayOutputStream out=new ByteArrayOutputStream();byte[] buffer=new byte[8192];int n;while((n=in.read(buffer))!=-1)out.write(buffer,0,n);in.close();return out.toByteArray();}
    static ClassNode node(byte[] value){ClassNode type=new ClassNode(Opcodes.ASM5);new ClassReader(value).accept(type,0);return type;}
    static String ownerName(String owner){return REMAP.map(owner);}
    static boolean fieldExists(String owner,String name,String descriptor)throws Exception{
        ClassNode actual=node(bytes(client,owner+".class"));for(Object item:actual.fields){FieldNode field=(FieldNode)item;String key=fields.get(owner+"/"+field.name);if(key!=null&&key.endsWith("/"+name)&&REMAP.mapDesc(field.desc).equals(descriptor))return true;}
        return actual.superName!=null&&names.containsKey(actual.superName)&&fieldExists(actual.superName,name,descriptor);
    }
    static boolean methodExists(String owner,String name,String descriptor)throws Exception{
        ClassNode actual=node(bytes(client,owner+".class"));for(Object item:actual.methods){MethodNode method=(MethodNode)item;String key=methods.get(owner+"/"+method.name+" "+method.desc);if((("<init>".equals(name)&&"<init>".equals(method.name))||(key!=null&&key.endsWith("/"+name)))&&REMAP.mapMethodDesc(method.desc).equals(descriptor))return true;}
        return !"<init>".equals(name)&&actual.superName!=null&&names.containsKey(actual.superName)&&methodExists(actual.superName,name,descriptor);
    }
    public static void main(String[] args)throws Exception{
        for(String line:Files.readAllLines(Paths.get(args[1]),java.nio.charset.StandardCharsets.UTF_8)){String[] parts=line.split(" ");if(parts[0].equals("CL:")){names.put(parts[1],parts[2]);reverse.put(parts[2],parts[1]);}else if(parts[0].equals("FD:"))fields.put(parts[1],parts[2]);else if(parts[0].equals("MD:"))methods.put(parts[1]+" "+parts[2],parts[3]);}
        client=new ZipFile(args[0]);Path stubs=Paths.get(args[2]);
        for(Path file:(Iterable<Path>)Files.walk(stubs)::iterator)if(file.toString().endsWith(".class")){
            ClassNode stub=node(Files.readAllBytes(file));String owner=reverse.get(stub.name);check(owner!=null,"Missing mapped stub type "+stub.name);
            for(Object item:stub.fields){FieldNode field=(FieldNode)item;check(fieldExists(owner,field.name,field.desc),"Wrong field signature "+stub.name+"/"+field.name+":"+field.desc);}
            for(Object item:stub.methods){MethodNode method=(MethodNode)item;if("<init>".equals(method.name)&&!stub.name.endsWith("GuiButton"))continue;check(methodExists(owner,method.name,method.desc),"Wrong method signature "+stub.name+"/"+method.name+method.desc);}
        }
        String manager=reverse.get("net/minecraft/network/NetworkManager");byte[] original=bytes(client,manager+".class");NetworkTransformer transformer=new NetworkTransformer();byte[] changed=transformer.transform(manager,"net.minecraft.network.NetworkManager",original);
        check(!Arrays.equals(changed,original),"Real NetworkManager was not transformed");check(Arrays.equals(transformer.transform(manager,"net.minecraft.network.NetworkManager",changed),changed),"Transformer is not idempotent");
        check(Arrays.equals(transformer.transform("other","other",original),original),"Transformer touched another class");
        int hooks=0,returns=0;for(Object item:node(changed).methods){MethodNode method=(MethodNode)item;if(!method.name.equals("channelActive")||!method.desc.equals("(Lio/netty/channel/ChannelHandlerContext;)V"))continue;for(AbstractInsnNode instruction=method.instructions.getFirst();instruction!=null;instruction=instruction.getNext()){if(instruction.getOpcode()==Opcodes.RETURN)returns++;if(instruction instanceof MethodInsnNode){MethodInsnNode call=(MethodInsnNode)instruction;if(call.owner.equals("dev/ziwen/mcws/client/LegacyBootstrap")&&call.name.equals("install"))hooks++;}}}
        check(hooks==returns&&hooks>0,"channelActive does not have exactly one hook per exit");StringWriter report=new StringWriter();CheckClassAdapter.verify(new ClassReader(changed),BuildAudit.class.getClassLoader(),false,new PrintWriter(report));check(report.toString().trim().isEmpty(),"ASM verification failed: "+report);
        String incoming=args[3].equals("1.7.10")?"net/minecraft/network/play/server/S3FPacketCustomPayload":"net/minecraft/network/play/server/SPacketCustomPayload";
        String outgoing=args[3].equals("1.7.10")?"net/minecraft/network/play/client/C17PacketCustomPayload":"net/minecraft/network/play/client/CPacketCustomPayload";
        String constructor=args[3].equals("1.7.10")?"(Ljava/lang/String;[B)V":"(Ljava/lang/String;Lnet/minecraft/network/PacketBuffer;)V";
        check(methodExists(reverse.get(outgoing),"<init>",constructor),"Wrong actual custom-payload constructor");
        boolean channel=false,payload=false;for(Object item:node(bytes(client,reverse.get(incoming)+".class")).fields){FieldNode field=(FieldNode)item;String descriptor=REMAP.mapDesc(field.desc);channel|=descriptor.equals("Ljava/lang/String;");payload|=descriptor.equals(args[3].equals("1.7.10")?"[B":"Lnet/minecraft/network/PacketBuffer;");}
        check(channel&&payload,"Wrong actual incoming custom-payload fields");
        if(!args[3].equals("1.7.10"))check(node(bytes(client,reverse.get("net/minecraft/network/PacketBuffer")+".class")).superName.equals("io/netty/buffer/ByteBuf"),"PacketBuffer is not a ByteBuf");
        Files.write(Paths.get(args[4]),changed);client.close();System.out.println("Official client SRG and real NetworkManager ASM checks passed: "+checks);
    }
}
