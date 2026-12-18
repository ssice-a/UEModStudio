#include "ModHubV8Commandlet.h"
#include "ModHubGraphBuilder.h"
#include "K2Node_AddComponentByClass.h"
#include "K2Node_GetArrayItem.h"
#include "Kismet/KismetSystemLibrary.h"
#include "Engine/GameInstance.h"
#include "Engine/GameViewportClient.h"
#include "Engine/LocalPlayer.h"
#include "Engine/World.h"
#include "LatentActions.h"
#include "Engine/LatentActionManager.h"
#include "Materials/Material.h"
#include "MaterialDomain.h"
#include "Engine/SkinnedAssetCommon.h"
#include "GameFramework/PlayerInput.h"
#include "UObject/StructOnScope.h"
#include "Widgets/SOverlay.h"
#include "Framework/Application/SlateApplication.h"
#include "Interfaces/ISlateNullRendererModule.h"
#include "AssetCompilingManager.h"

UModHubV8Commandlet::UModHubV8Commandlet()
{
    IsClient = IsServer = false;
    IsEditor = LogToConsole = true;
}

namespace ModHubV8
{
using ModHubV6::FBPContext;
using Node = UEdGraphNode;
using Pin = UEdGraphPin;
static const FName Ret(TEXT("ReturnValue")), Self(TEXT("self"));

// Snapshot node identities before deleting any nodes. This patch targets the local
// V7 content only. Validate all anchors before changing or saving a package.
struct Graph
{
    FBPContext& C;
    UEdGraph* G;
    TArray<Node*> N;
    Graph(FBPContext& In, UBlueprint* B, const TCHAR* Name, int Count) : C(In), G(C.FindGraph(B, Name))
    {
        if (!G || G->Nodes.Num() != Count)
        {
            C.Fail(FString::Printf(TEXT("Wrong V7 graph: %s.%s expected %d nodes"), *B->GetName(), Name, Count));
            return;
        }
        for (Node* V : G->Nodes) N.Add(V);
    }
    void Check(int I, FName Member)
    {
        auto* F = N.IsValidIndex(I) ? Cast<UK2Node_CallFunction>(N[I]) : nullptr;
        if (!F || F->FunctionReference.GetMemberName()!=Member)
            C.Fail(FString::Printf(TEXT("V7 anchor mismatch for %s at %d"), *Member.ToString(), I));
    }
    Pin* Out(int I, FName P=TEXT("then")) { return C.Pin(N[I],P,EGPD_Output); }
    void Cut(int I, FName P=TEXT("then")) { if (Pin* X=Out(I,P)) X->BreakAllPinLinks(); }
    void Route(int I, int J, FName P=TEXT("then")) { Cut(I,P); C.ConnectExec(N[I],P,N[J]); }
    void Drop(int A,int B)
    {
        for(int I=A;I<=B;++I){ N[I]->BreakAllNodeLinks(); G->RemoveNode(N[I]); }
    }
};

static UBlueprint* Asset(const TCHAR* Name)
{
    return LoadObject<UBlueprint>(nullptr,*FString::Printf(TEXT("/Game/ModHub/Core/%s.%s"), Name, Name));
}

static UK2Node_IfThenElse* IfValid(FBPContext& C, UEdGraph* G, Pin* P, int X, int Y)
{
    auto* IsValid = C.MakeCall(G,UKismetSystemLibrary::StaticClass(),TEXT("IsValid"),{double(X),double(Y+130)});
    C.ConnectPins(P,C.Pin(IsValid,TEXT("Object")));
    auto* Branch = C.MakeBranch(G,{double(X+200),double(Y)});
    C.Connect(IsValid,Ret,Branch,TEXT("Condition"));
    return Branch;
}

// A PC-local, non-replicated handle. Panel is UUserWidget, so the component
// has no dependency on the ModHub class or on the template animation BP.
static UBlueprint* MakeLink(FBPContext& C)
{
    UPackage* Pkg = CreatePackage(TEXT("/Game/ModHub/Core/BP_ModHubLink"));
    auto* B = FKismetEditorUtilities::CreateBlueprint(UActorComponent::StaticClass(),Pkg,TEXT("BP_ModHubLink"),
        BPTYPE_Normal,UBlueprint::StaticClass(),UBlueprintGeneratedClass::StaticClass());
    FAssetRegistryModule::AssetCreated(B);
    C.EnsureMemberVar(B,TEXT("Panel"),C.ObjectType(UUserWidget::StaticClass()));
    FKismetEditorUtilities::CompileBlueprint(B);
    auto* G = C.FindGraph(B,TEXT("EventGraph"));
    if (!G) { C.Fail(TEXT("Component event graph missing")); return nullptr; }
    while (!G->Nodes.IsEmpty()) G->RemoveNode(G->Nodes.Last());
    auto* Panel=C.MakeSelfVarGet(G,TEXT("Panel"),{0,220});
    Pin* W=C.Pin(Panel,TEXT("Panel"));
    auto* Tick=C.MakeReceiveEvent(G,UActorComponent::StaticClass(),TEXT("ReceiveTick"),{0,0});
    auto* Valid=IfValid(C,G,W,200,0);
    C.ConnectThen(Tick,Valid);
    auto* InVP=C.MakeCall(G,UUserWidget::StaticClass(),TEXT("IsInViewport"),{600,130});
    C.ConnectPins(W,C.Pin(InVP,Self));
    auto* In=C.MakeBranch(G,{840,0});
    C.ConnectThen(Valid,In);
    C.Connect(InVP,Ret,In,TEXT("Condition"));
    auto* Add=C.MakeCall(G,UUserWidget::StaticClass(),TEXT("AddToViewport"),{1080,0});
    C.ConnectExec(In,TEXT("else"),Add);
    C.ConnectPins(W,C.Pin(Add,Self));
    C.SetDef(Add,TEXT("ZOrder"),TEXT("9999"));
    auto* End=C.MakeReceiveEvent(G,UActorComponent::StaticClass(),TEXT("ReceiveEndPlay"),{0,480});
    auto* Exit=IfValid(C,G,W,200,480);
    C.ConnectThen(End,Exit);
    auto* Remove=C.MakeCall(G,UWidget::StaticClass(),TEXT("RemoveFromParent"),{660,480});
    C.ConnectThen(Exit,Remove);
    C.ConnectPins(W,C.Pin(Remove,Self));
    auto* Clear=C.MakeSelfVarSet(G,TEXT("Panel"),{900,480});
    C.ConnectThen(Remove,Clear);
    if (!C.bOk || !C.CompileBlueprintChecked(B)) return nullptr;
    auto* D=B->GeneratedClass->GetDefaultObject<UActorComponent>();
    if(!D->PrimaryComponentTick.bCanEverTick) C.Fail(TEXT("Recovery tick is disabled"));
    D->PrimaryComponentTick.TickInterval=0.12f;
    D->PrimaryComponentTick.bTickEvenWhenPaused=true;
    D->PrimaryComponentTick.bStartWithTickEnabled=true;
    return B;
}

static void Bridge(Graph& A,UClass* Link)
{
    auto& C=A.C;
    auto* G=A.G;
    // Both initialize and retry use the local controller, never a widget iterator.
    A.Drop(16,19); A.Drop(25,25);
    A.Route(1,103,TEXT("then_1"));
    A.Route(94,103);
    A.Cut(103);
    Pin* PC=A.Out(20,Ret);
    auto* Find=C.MakeCall(G,AActor::StaticClass(),TEXT("GetComponentByClass"),{-600,1150});
    C.SetDefObj(Find,TEXT("ComponentClass"),Link);
    C.ConnectPins(PC,C.Pin(Find,Self));
    auto* HasLink=IfValid(C,G,C.Pin(Find,Ret),-400,930);
    C.ConnectThen(A.N[103],HasLink);

    auto* Add=C.SpawnNode<UK2Node_AddComponentByClass>(G,{110,1210});
    Add->AllocateDefaultPins();
    C.SetDefObj(Add,TEXT("Class"),Link);
    C.ConnectPins(PC,C.Pin(Add,Self));
    C.ConnectExec(HasLink,TEXT("else"),Add);
    auto* Added=IfValid(C,G,Add->GetResultPin(),410,1210);
    C.ConnectThen(Add,Added);
    C.ConnectThen(Added,A.N[21]);
    // GetComponentByClass has a dependent return type in K2. Cache the
    // result of the lookup for the cast and share the old registration tail.
    auto* Get=C.MakeExtVarGet(G,Link,TEXT("Panel"),{190,780});
    C.Connect(Find,Ret,Get,Self);
    C.ConnectThen(HasLink,A.N[26]);
    C.Connect(Get,TEXT("Panel"),A.N[26],TEXT("Object"));
    C.ConnectExec(A.N[26],TEXT("CastFailed"),A.N[21]);
    auto* Set=C.MakeExtVarSet(G,Link,TEXT("Panel"),{1520,1230});
    C.Connect(Find,Ret,Set,Self);
    C.ConnectPins(CastChecked<UK2Node_DynamicCast>(A.N[22])->GetCastResultPin(),C.Pin(Set,TEXT("Panel"),EGPD_Input));
    A.Cut(23);
    C.ConnectThen(A.N[23],Set);
    C.ConnectThen(Set,A.N[24]);

    // If a character is initialized before the first controller, PP may
    // never update. Schedule bounded world-time retries owned by this instance.
    // Never register a replaced/disposed instance from a latent callback.
    auto* Waits=C.MakeSelfVarGet(G,TEXT("V8Waits"),{-1130,1780});
    auto* Budget=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("Less_IntInt"),{-920,1780});
    C.Connect(Waits,TEXT("V8Waits"),Budget,TEXT("A"));
    C.SetDef(Budget,TEXT("B"),TEXT("20"));
    auto* Retry=C.MakeBranch(G,{-690,1640});
    C.Connect(Budget,Ret,Retry,TEXT("Condition"));
    C.ConnectExec(A.N[103],TEXT("else"),Retry);
    C.ConnectExec(A.N[22],TEXT("CastFailed"),Retry);
    auto* Inc=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("Add_IntInt"),{-670,1890});
    C.Connect(Waits,TEXT("V8Waits"),Inc,TEXT("A"));
    C.SetDef(Inc,TEXT("B"),TEXT("1"));
    auto* Count=C.MakeSelfVarSet(G,TEXT("V8Waits"),{-400,1640});
    C.ConnectThen(Retry,Count);
    C.Connect(Inc,Ret,Count,TEXT("V8Waits"));
    auto* Delay=C.MakeCall(G,UKismetSystemLibrary::StaticClass(),TEXT("Delay"),{-130,1640});
    C.SetDef(Delay,TEXT("Duration"),TEXT("0.25"));
    C.ConnectThen(Count,Delay);
    auto* Already=IfValid(C,G,A.Out(31,TEXT("CachedModHub")),130,1640);
    C.ConnectThen(Delay,Already);
    auto* Alive=IfValid(C,G,A.Out(32,Ret),560,1640);
    C.ConnectExec(Already,TEXT("else"),Alive);
    auto* Current=C.MakeCall(G,USkeletalMeshComponent::StaticClass(),TEXT("GetPostProcessInstance"),{1010,1640});
    C.Connect(A.N[32],Ret,Current,Self);
    auto* Same=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("EqualEqual_ObjectObject"),{1280,1810});
    C.Connect(Current,Ret,Same,TEXT("A"));
    C.Connect(A.N[33],Self,Same,TEXT("B"));
    auto* StillOwned=C.MakeBranch(G,{1520,1640});
    C.ConnectThen(Alive,StillOwned);
    C.Connect(Same,Ret,StillOwned,TEXT("Condition"));
    C.ConnectThen(StillOwned,A.N[103]);
    auto* Reset=C.MakeSelfVarSet(G,TEXT("V8Waits"),{2010,1460});
    C.ConnectThen(A.N[37],Reset);

    // All changes are already fanned out by ApplyGroupState/ApplyMorphValue.
    // No revision replay on every other bridge. Leave animation playback
    // and the original linked post-process graph alone.
    A.Route(39,68,TEXT("then_1"));
    A.Drop(69,73); A.Drop(80,82); A.Drop(84,91);
    A.Drop(117,136);
    // If a controller ended, the new PC will not own this panel.
    auto* Owner=C.MakeCall(G,UUserWidget::StaticClass(),TEXT("GetOwningPlayer"),{1450,2400});
    C.Connect(A.N[63],TEXT("CachedModHub"),Owner,Self);
    auto* HasOwner=IfValid(C,G,C.Pin(Owner,Ret),1680,2270);
    C.ConnectThen(A.N[68],HasOwner);
    C.ConnectExec(HasOwner,TEXT("else"),A.N[79]);
}

static void Scene(Graph& S,Graph& W, Graph& Hot,Graph& R,Graph& OldHost)
{
    auto& C=S.C;
    // The old world actor is no longer spawned. Keep the asset for package compatibility.
    OldHost.Drop(0,28);
    W.Drop(132,143);
    // Construct runs again if the viewport is cleared. Do not reload the save,
    // reset tabs or collapse an already open panel on re-attachment.
    W.Cut(0);
    auto* Init=C.MakeSelfVarGet(W.G,TEXT("V8Initialized"),{-750,340});
    auto* Once=C.MakeBranch(W.G,{-540,220});
    C.Connect(Init,TEXT("V8Initialized"),Once,TEXT("Condition"));
    C.ConnectThen(W.N[0],Once);
    auto* Remember=C.MakeSelfVarSet(W.G,TEXT("V8Initialized"),{-310,220});
    C.SetDef(Remember,TEXT("V8Initialized"),TEXT("true"));
    C.ConnectExec(Once,TEXT("else"),Remember);
    C.ConnectThen(Remember,W.N[2]);
    // No forced class loads for plot, generic characters or interacting actors.
    W.Route(18,118); W.Route(119,127);
    W.Drop(19,20); W.Drop(120,126);
    // Reuse V7's real-time clock. Only a pawn/view-target edge may enumerate
    // that specific actor's components. Never check component counts on tick.
    S.Route(6,10); S.Route(10,23);
    S.Drop(7,8); S.Drop(11,16); S.Drop(27,27); S.Drop(29,29);
    S.Route(33,36); S.Route(63,68);
    S.Drop(34,34); S.Drop(38,47); S.Drop(49,59); S.Drop(64,64);
    S.Drop(70,145);
    C.SetDef(S.N[19],TEXT("B"),TEXT("0.10"));
    S.Cut(24,TEXT("then_6"));
    S.Route(24,146,TEXT("then_5"));
    S.Route(147,148);
    // Retain one immediate pass on the registered handles when a key is pressed.
    // Stamp that pass, too, so a key on the watchdog boundary is not double work.
    Hot.Drop(1,13); Hot.Drop(15,25);
    auto* Last=C.MakeSelfVarSet(Hot.G,TEXT("LastCompCheckTime"),{370,0});
    C.ConnectThen(Hot.N[0],Last);
    C.Connect(Hot.N[14],Ret,Last,TEXT("LastCompCheckTime"));
    C.ConnectThen(Last,Hot.N[26]);

    R.Route(17,21); R.Drop(18,20); // Track/Prune already maintain parallel lengths.
    // Only write visibility when it actually changes.
    R.Cut(63); R.Cut(64);
    auto* Changed=C.MakeCall(R.G,UKismetMathLibrary::StaticClass(),TEXT("NotEqual_BoolBool"),{5800,1650});
    C.Connect(R.N[34],TEXT("L_Vis"),Changed,TEXT("A"));
    C.Connect(R.N[66],TEXT("L_PrevVis"),Changed,TEXT("B"));
    auto* Br=C.MakeBranch(R.G,{6040,1480});
    C.Connect(Changed,Ret,Br,TEXT("Condition"));
    C.ConnectThen(R.N[63],Br);
    C.ConnectThen(Br,R.N[64]);
    C.ConnectThen(R.N[64],R.N[65]);
    C.ConnectExec(Br,TEXT("else"),R.N[65]);
}


// Use K2's array-element reference for nested config reads. No struct-valued
// temporaries survive the call and there is no mutation of these arrays here.
static void ReferenceItem(Graph& Q,int Id)
{
    auto& C=Q.C;
    auto* Old=Q.N[Id];
    auto* Ref=C.SpawnNode<UK2Node_GetArrayItem>(Q.G,{double(Old->NodePosX),double(Old->NodePosY)});
    Ref->AllocateDefaultPins(); // UE 5.4 defaults to Get (by ref)
    auto* Array=C.Pin(Old,TEXT("TargetArray"),EGPD_Input);
    auto* Index=C.Pin(Old,TEXT("Index"),EGPD_Input);
    if(!Array || !Index || Array->LinkedTo.Num()!=1 || Index->LinkedTo.Num()!=1)
    { C.Fail(TEXT("Expected an indexed toggle read")); return; }
    C.ConnectPins(Array->LinkedTo[0],Ref->GetTargetArrayPin());
    C.ConnectPins(Index->LinkedTo[0],Ref->GetIndexPin());
    if(!Ref->GetResultPin()->PinType.bIsReference) { C.Fail(TEXT("Config read is a copy")); return; }
    TArray<Pin*> Uses=C.Pin(Old,TEXT("Item"),EGPD_Output)->LinkedTo;
    Q.Drop(Id,Id);
    for(auto* Use:Uses) C.ConnectPins(Ref->GetResultPin(),Use);
}

static Pin* TabAt(Graph& Q,Pin* Index,double X,double Y)
{
    auto& C=Q.C;
    auto* Tabs=C.MakeSelfVarGet(Q.G,TEXT("TabButtons"),{X,Y});
    auto* Get=C.MakeArrayCall(Q.G,TEXT("Array_Get"),{X+200,Y});
    C.Connect(Tabs,TEXT("TabButtons"),Get,TEXT("TargetArray"));
    C.ConnectPins(Index,C.Pin(Get,TEXT("Index")));
    return C.Pin(Get,TEXT("Item"));
}

// One sparse slot table per ModId, indexed by material ID. 0 is untouched,
// -1 hidden, +1 shown. Complex mods keep their parameter/name-aware path.
static void CacheSlots(Graph& Q,Graph& R,Graph& Full,Graph& Cycle,Graph& Track,UClass* Tab)
{
    auto& C=Q.C;
    ReferenceItem(Q,4);
    ReferenceItem(Q,6);
    auto* G=Q.G;
    auto* Button=TabAt(Q,Q.Out(0,TEXT("ModIndex")),0,1570);
    auto* Flags=C.MakeExtVarGet(G,Tab,TEXT("V8Slots"),{750,1630});
    C.ConnectPins(Button,C.Pin(Flags,Self));
    auto* Seq=C.MakeSequence(G,2,{-280,180});
    Q.Cut(0);
    C.ConnectThen(Q.N[0],Seq);
    C.ConnectExec(Seq,TEXT("then_1"),Q.N[9]);
    auto* Valid=IfValid(C,G,Button,370,1360);
    C.ConnectExec(Seq,TEXT("then_0"),Valid);
    auto* Complex=C.MakeExtVarSet(G,Tab,TEXT("V8Complex"),{1930,1980});
    C.ConnectPins(Button,C.Pin(Complex,Self));
    C.SetDef(Complex,TEXT("V8Complex"),TEXT("true"));
    auto* Any=C.MakeBoolOp(G,TEXT("BooleanOR"),3,{1230,1990});
    int k=0;
    for(auto* Name:{TEXT("MatParamNames_"),TEXT("ShowSlotNames_"),TEXT("HideSlotNames_")})
    {
        auto* Len=C.MakeArrayCall(G,TEXT("Array_Length"),{710,1830.+k*120});
        C.ConnectPins(C.PinPrefix(Q.N[26],Name,EGPD_Output),C.Pin(Len,TEXT("TargetArray")));
        auto* Has=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("Greater_IntInt"),{960,1830.+k*120});
        C.Connect(Len,Ret,Has,TEXT("A"));
        C.Connect(Has,Ret,Any,k==0?TEXT("A"):k==1?TEXT("B"):TEXT("C"));
        ++k;
    }
    auto* Test=C.MakeBranch(G,{1500,1360});
    C.ConnectThen(Valid,Test);
    C.Connect(Any,Ret,Test,TEXT("Condition"));
    C.ConnectThen(Test,Complex);
    auto* Order=C.MakeSequence(G,2,{1730,1440});
    C.ConnectExec(Test,TEXT("else"),Order);
    for(int Show=0;Show<2;++Show)
    {
        double Y=1260+Show*420;
        auto* Loop=C.MakeMacro(G,TEXT("ForEachLoop"),{1980,Y});
        C.ConnectExec(Order,Show?TEXT("then_1"):TEXT("then_0"),Loop);
        C.ConnectPins(C.PinPrefix(Q.N[26],Show?TEXT("ShowSlots_"):TEXT("HideSlots_"),EGPD_Output),C.Pin(Loop,TEXT("Array")));
        auto* Range=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("InRange_IntInt"),{2220,Y+130});
        C.Connect(Loop,TEXT("Array Element"),Range,TEXT("Value"));
        C.SetDef(Range,TEXT("Min"),TEXT("0"));
        C.SetDef(Range,TEXT("Max"),TEXT("255"));
        C.SetDef(Range,TEXT("InclusiveMin"),TEXT("true"));
        C.SetDef(Range,TEXT("InclusiveMax"),TEXT("true"));
        auto* In=C.MakeBranch(G,{2490,Y});
        C.ConnectExec(Loop,TEXT("LoopBody"),In);
        C.Connect(Range,Ret,In,TEXT("Condition"));
        C.ConnectExec(In,TEXT("else"),Complex);
        auto* Set=C.MakeArrayCall(G,TEXT("Array_Set"),{2720,Y});
        C.ConnectThen(In,Set);
        C.Connect(Flags,TEXT("V8Slots"),Set,TEXT("TargetArray"));
        C.Connect(Loop,TEXT("Array Element"),Set,TEXT("Index"));
        C.SetDef(Set,TEXT("Item"),Show?TEXT("1"):TEXT("-1"));
        C.SetDef(Set,TEXT("bSizeToFit"),TEXT("true"));
    }

    // Same asset + confirmed visibility: no name lookup, FString joins or
    // nested config traversal. The same numeric path handles late arrivals.
    auto Apply=[&](Graph& H,int Gate,int Slow,Pin* Index,Pin* Mesh,int End,double X,double Y){
        auto* T=TabAt(H,Index,X,Y+180);
        auto* NeedFull=C.MakeExtVarGet(H.G,Tab,TEXT("V8Complex"),{X+410,Y+180});
        C.ConnectPins(T,C.Pin(NeedFull,Self));
        auto* Fallback=C.MakeBranch(H.G,{X+660,Y});
        C.Connect(NeedFull,TEXT("V8Complex"),Fallback,TEXT("Condition"));
        H.Cut(Gate);
        C.ConnectThen(H.N[Gate],Fallback);
        C.ConnectThen(Fallback,H.N[Slow]);
        auto* Fast=C.MakeSelfCall(H.G,TEXT("V8SyncSlots"),{X+960,Y+210});
        C.ConnectExec(Fallback,TEXT("else"),Fast);
        C.ConnectPins(Mesh,C.Pin(Fast,TEXT("TargetMesh")));
        C.ConnectPins(Index,C.Pin(Fast,TEXT("ModIndex")));
        if(End>=0) C.ConnectThen(Fast,H.N[End]);
    };
    Apply(R,75,76,R.Out(59,TEXT("Item")),R.Out(21,TEXT("Array Element")),-1,7040,2180);
    Apply(Full,2,7,Full.Out(0,TEXT("ModIndex")),Full.Out(0,TEXT("TargetMesh")),23,600,-390);
    ReferenceItem(Full,19);
    ReferenceItem(Cycle,4);
    // Only undo an old mod's hidden slots on reuse; never call ShowAll on
    // a replacement character that may have its own hidden equipment.
    auto Restore=[&](Graph& H,int Start,int Old,Pin* Mesh,Pin* Index){
        auto* F=C.MakeSelfCall(H.G,TEXT("V8SyncSlots"),{double(H.N[Old]->NodePosX),double(H.N[Old]->NodePosY)});
        H.Drop(Old,Old);
        C.ConnectThen(H.N[Start],F);
        C.ConnectPins(Mesh,C.Pin(F,TEXT("TargetMesh")));
        C.ConnectPins(Index,C.Pin(F,TEXT("ModIndex")));
        C.SetDef(F,TEXT("Restore"),TEXT("true"));
    };
    Restore(R,57,58,R.Out(21,TEXT("Array Element")),R.Out(55,TEXT("L_OldIdx")));
    Restore(Track,31,32,Track.Out(0,TEXT("TargetMesh")),Track.Out(27,TEXT("L_OldMod")));
    Track.Route(2,12); Track.Drop(7,10);
}

static void SyncSlots(Graph& H,UClass* Tab,UClass* Lib)
{
    auto& C=H.C;
    auto* G=H.G;
    auto* Button=TabAt(H,H.Out(0,TEXT("ModIndex")),160,240);
    auto* Flags=C.MakeExtVarGet(G,Tab,TEXT("V8Slots"),{630,230});
    C.ConnectPins(Button,C.Pin(Flags,Self));
    auto* Loop=C.MakeMacro(G,TEXT("ForEachLoop"),{880,0});
    C.ConnectThen(H.N[0],Loop);
    C.Connect(Flags,TEXT("V8Slots"),Loop,TEXT("Array"));
    auto* Nonzero=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("NotEqual_IntInt"),{1180,180});
    auto* Visible=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("Greater_IntInt"),{1220,340});
    for(auto* F:{Nonzero,Visible}) C.Connect(Loop,TEXT("Array Element"),F,TEXT("A"));
    auto* Show=C.MakeBoolOp(G,TEXT("BooleanOR"),2,{1520,340});
    C.Connect(Visible,Ret,Show,TEXT("A"));
    C.Connect(H.N[0],TEXT("Restore"),Show,TEXT("B"));
    auto* SkipShown=C.MakeBoolOp(G,TEXT("BooleanAND"),2,{1480,540});
    C.Connect(Visible,Ret,SkipShown,TEXT("A"));
    C.Connect(H.N[0],TEXT("Restore"),SkipShown,TEXT("B"));
    auto* Owned=C.MakeBranch(G,{1430,0});
    C.ConnectExec(Loop,TEXT("LoopBody"),Owned);
    C.Connect(Nonzero,Ret,Owned,TEXT("Condition"));
    auto* Skip=C.MakeBranch(G,{1670,0});
    C.ConnectThen(Owned,Skip);
    C.Connect(SkipShown,Ret,Skip,TEXT("Condition"));
    auto* Enforce=C.MakeCall(G,Lib,TEXT("EnforceSlotVisibleAllLODs"),{1920,0});
    C.ConnectExec(Skip,TEXT("else"),Enforce);
    C.Connect(Loop,TEXT("Array Index"),Enforce,TEXT("MaterialSlotIndex"));
    C.Connect(Show,Ret,Enforce,TEXT("bShow"));
    C.Connect(H.N[0],TEXT("TargetMesh"),Enforce,TEXT("TargetMesh"));
}

static void Registry(Graph& Reg,Graph& Find,Graph& Single,Graph& Prune)
{
    auto& C=Reg.C;
    // No second showcase registry or correlated arrays. A UI actor that
    // is the first instance of a mod must be visible to the focus selector.
    auto* All=C.MakeSelfVarGet(Find.G,TEXT("TrackedMeshes"),{530,440});
    Find.Drop(6,6);
    C.Connect(All,TEXT("TrackedMeshes"),Find.N[7],TEXT("Array"));
    Single.Drop(44,49);
    Prune.Drop(30,42);
    Reg.Drop(154,161); Reg.Route(12,1);
    auto* Alias=C.MakeCall(Reg.G,UKismetMathLibrary::StaticClass(),TEXT("NotEqual_ObjectObject"),{1040,2160});
    C.Connect(Reg.N[143],TEXT("Item"),Alias,TEXT("A"));
    C.Connect(Reg.N[0],TEXT("ConfigAsset"),Alias,TEXT("B"));
    auto* Different=C.MakeBranch(Reg.G,{1310,1970});
    C.Connect(Alias,Ret,Different,TEXT("Condition"));
    Reg.Cut(145);
    C.ConnectThen(Reg.N[145],Different);
    C.ConnectThen(Different,Reg.N[148]);
    C.ConnectExec(Different,TEXT("else"),Reg.N[8]);
}

static bool NoScans(FBPContext& C,UBlueprint* BP)
{
    TArray<UEdGraph*> Graphs;
    BP->GetAllGraphs(Graphs);
    for(auto* G: Graphs) for(Node* V: G->Nodes) if(auto* F=Cast<UK2Node_CallFunction>(V))
    {
        FString Fn=F->FunctionReference.GetMemberName().ToString();
        if(Fn.StartsWith(TEXT("GetAllActors")) || Fn.StartsWith(TEXT("GetAllWidgets")) ||
           Fn==TEXT("GetActorOfClass") || Fn==TEXT("Map_Values"))
            return C.Fail(G->GetName()+TEXT(" contains ")+Fn);
    }
    return true;
}



// Runs in a throw-away UE game world, never in the installed game.
static int Smoke(bool Perf)
{
    if(!FSlateApplication::IsInitialized())
    {
        FSlateApplication::Create();
        FSlateApplication::Get().InitializeRenderer(FModuleManager::LoadModuleChecked<ISlateNullRendererModule>("SlateNullRenderer").CreateSlateNullRenderer());
    }
    auto* GI=NewObject<UGameInstance>(GEngine);
    GI->InitializeStandalone();
    auto* World=GI->GetWorld();
    auto* Ctx=GI->GetWorldContext();
    auto* VP=NewObject<UGameViewportClient>(GEngine);
    Ctx->GameViewport=VP;
    VP->Init(*Ctx,GI,false);
    auto Overlay=SNew(SOverlay);
    VP->SetViewportOverlayWidget(nullptr,Overlay);
    FString Error;
    auto* LP=GI->CreateLocalPlayer(0,Error,false);
    APlayerController* PC=nullptr;
    auto StartPC=[&](){
        PC=World->SpawnActor<APlayerController>();
        if(!LP||!PC) return false;
        PC->SetPlayer(LP);
        return UGameplayStatics::GetPlayerController(World,0)==PC;
    };
    if(Perf && !StartPC()) return 11;
    UBlueprint* Link=Perf?nullptr:Asset(TEXT("BP_ModHubLink"));
    auto* BP=LoadObject<UBlueprint>(nullptr,TEXT("/Game/ModHub/Configs/ABP_Bridge_ashley_world_mod.ABP_Bridge_ashley_world_mod"));
    auto* Template=LoadObject<USkeletalMesh>(nullptr,TEXT("/Engine/EditorMeshes/SkeletalMesh/DefaultSkeletalMesh.DefaultSkeletalMesh"));
    if(!BP||(!Perf&&!Link)||!Template) return 13;
    auto Read=[](UObject* Obj,FName Name){
        auto* P=FindFProperty<FObjectPropertyBase>(Obj->GetClass(),Name);
        return P ? P->GetObjectPropertyValue_InContainer(Obj) : nullptr;
    };
    auto* Config=Read(BP->GeneratedClass->GetDefaultObject(),TEXT("ModConfigAsset"));
    if(!Config) return 14;
    // Stock skeleton in this sandbox, so skip linking the game's character rig.
    auto* PP=Config->GetClass()->FindPropertyByName(TEXT("OriginalPostProcessClass"));
    if(PP) PP->ClearValue_InContainer(Config);
    FAssetCompilingManager::Get().FinishAllCompilation();
    auto* Mesh=DuplicateObject<USkeletalMesh>(Template,GetTransientPackage(),TEXT("SK_AshleyWorld_C_Body01"));
    Mesh->GetMaterials().SetNum(16);
    Mesh->SetPostProcessAnimBlueprint(BP->GeneratedClass.Get());
    FAssetCompilingManager::Get().FinishAllCompilation();
    auto Spawn=[&](bool Disabled) {
        auto* Actor=World->SpawnActor<AActor>();
        auto* M=NewObject<USkeletalMeshComponent>(Actor);
        Actor->SetRootComponent(M);
        M->SetDisablePostProcessBlueprint(Disabled);
        M->SetSkeletalMesh(Mesh);
        M->RegisterComponent();
        return M;
    };
    auto* M1=Spawn(true);
    if(!Perf){
        if(!StartPC()) return 12;
        World->GetLatentActionManager().ProcessLatentActions(nullptr,0.30f);
    }
    if(!M1->GetPostProcessInstance()) return 32;
    auto* Hub=Cast<UUserWidget>(Read(M1->GetPostProcessInstance(),TEXT("CachedModHub")));
    if(!Hub || !Hub->IsInViewport()) return 15;
    auto* M2=Spawn(false);
    if(Perf)
    {
        PC->Possess(World->SpawnActor<APawn>());
        auto* Empty=Asset(TEXT("WBP_ModTabButton"));
        TArray<UObject*> Noise;
        auto* Init=M1->GetPostProcessInstance()->FindFunctionChecked(TEXT("BlueprintInitializeAnimation"));
        auto* Scene=Hub->FindFunctionChecked(TEXT("ProcessSceneEvents"));
        auto* Sync=Hub->FindFunctionChecked(TEXT("SyncForHotkey"));
        auto* Tick=Hub->FindFunctionChecked(TEXT("Tick"));
        FStructOnScope Args(Tick);
        auto* Delta=FindFProperty<FFloatProperty>(Tick,TEXT("InDeltaTime"));
        Delta->SetPropertyValue_InContainer(Args.GetStructMemory(),1.f/60);
        for(int Count : {0,2000})
        {
            while(Noise.Num()<Count) Noise.Add(NewObject<UUserWidget>(GI,Empty->GeneratedClass.Get()));
            auto Measure=[&](const TCHAR* What, int N, auto Fn){
                for(int i=0;i<15;i++) Fn();
                TArray<double> Samples;
                for(int Trial=0;Trial<9;Trial++)
                {
                    double Start=FPlatformTime::Seconds();
                    for(int i=0;i<N;i++) { GInitRunaway(); Fn(); }
                    Samples.Add((FPlatformTime::Seconds()-Start)*1e6/N);
                }
                Samples.Sort();
                UE_LOG(LogModHubV6,Display,TEXT("PERF %s extraWidgets=%d count=%d median_us=%.3f min=%.3f max=%.3f"),
                    What,Count,N,Samples[4],Samples[0],Samples.Last());
            };
            auto Advance=[&](){
                World->RealTimeSeconds+=1./60;
                World->TimeSeconds+=1./60;
                M1->SetLastRenderTime(World->TimeSeconds);
                M2->SetLastRenderTime(World->TimeSeconds);
            };
            PC->bShowMouseCursor=true;
            Measure(TEXT("bridge_init"),100,[&](){ M1->GetPostProcessInstance()->ProcessEvent(Init,nullptr); });
            Measure(TEXT("scene"),1200,[&](){ Advance(); Hub->ProcessEvent(Scene,&PC); });
            Measure(TEXT("widget_tick"),1200,[&](){ Advance(); Hub->ProcessEvent(Tick,Args.GetStructMemory()); });
            Measure(TEXT("hotkey_sync"),200,[&](){ Advance(); Hub->ProcessEvent(Sync,&PC); });
        }
        Hub->RemoveFromParent();
        World->DestroyWorld(false);
        GEngine->DestroyWorldContext(World);
        return 0;
    }
    auto* Anchor=PC->GetComponentByClass(Link->GeneratedClass.Get());
    if(!Anchor || Read(Anchor,TEXT("Panel"))!=Hub) return 16;
    auto Num=[&](FName Key){
        auto* P=FindFProperty<FArrayProperty>(Hub->GetClass(),Key);
        return FScriptArrayHelper(P,P->ContainerPtrToValuePtr<void>(Hub)).Num();
    };
    UE_LOG(LogModHubV6,Display,TEXT("Test tracking: %d instances, %d configs, viewport %d, link interval %.3f"),
        Num(TEXT("TrackedMeshes")),Num(TEXT("BoundConfigs")),Hub->IsInViewport(),Anchor->PrimaryComponentTick.TickInterval);
    if(Num(TEXT("TrackedMeshes"))!=2 || Num(TEXT("BoundConfigs"))!=1) return 17;
    auto Apply=[&](int State){
        struct {int32 ModIndex,GroupIndex,NewStateIndex;} Args={0,0,State};
        Hub->ProcessEvent(Hub->FindFunctionChecked(TEXT("ApplyGroupState")),&Args);
    };
    Apply(1);
    auto Hidden=[](USkeletalMeshComponent* M){return !M->IsMaterialSectionShown(0,0) && M->IsMaterialSectionShown(6,0);};
    if(!Hidden(M1)||!Hidden(M2)) return 18;
    auto* M3=Spawn(true);
    if(!Hidden(M3)||Num(TEXT("TrackedMeshes"))!=3) return 19;
    auto* Rec=Hub->FindFunctionChecked(TEXT("ReconcileTrackedMeshes"));
    Hub->ProcessEvent(Rec,nullptr);
    M1->SetMaterial(0,UMaterial::GetDefaultMaterial(MD_Surface));
    if(!Hidden(M1)) return 20;
    M1->ShowMaterialSection(0,INDEX_NONE,true,0);
    if(Hidden(M1)) return 21;
    World->RealTimeSeconds+=0.50;
    World->TimeSeconds+=0.50;
    M1->SetLastRenderTime(World->TimeSeconds);
    Hub->ProcessEvent(Rec,nullptr);
    if(!Hidden(M1)) return 22;
    Hub->RemoveFromParent();
    if(Hub->IsInViewport()) return 23;
    float Delta=0.13f;
    Anchor->ProcessEvent(Anchor->FindFunctionChecked(TEXT("ReceiveTick")),&Delta);
    if(!Hub->IsInViewport() || Num(TEXT("TrackedMeshes"))!=3) return 24;
    Apply(0);
    if(!M1->IsMaterialSectionShown(0,0)||!M2->IsMaterialSectionShown(0,0)||M3->IsMaterialSectionShown(6,0)) return 25;
    if(!PC->PlayerInput) return 27;
    auto* WidgetTick=Hub->FindFunctionChecked(TEXT("Tick"));
    FStructOnScope TickArgs(WidgetTick);
    auto* DeltaField=FindFProperty<FFloatProperty>(WidgetTick,TEXT("InDeltaTime"));
    DeltaField->SetPropertyValue_InContainer(TickArgs.GetStructMemory(),1.f/60);
    auto Key=[&](FKey K,EInputEvent E){
        PC->PlayerInput->InputKey(FInputKeyParams(K,E,E==IE_Pressed?1.0:0.0,false));
        PC->PlayerInput->ProcessInputStack({},1.f/60,false);
        Hub->ProcessEvent(WidgetTick,TickArgs.GetStructMemory());
    };
    auto IsOpen=[&](){return FindFProperty<FBoolProperty>(Hub->GetClass(),TEXT("bHubVisible"))->GetPropertyValue_InContainer(Hub);};
    PC->bShowMouseCursor=true;
    Apply(0);
    Key(EKeys::F8,IE_Pressed);
    if(!IsOpen()) return 28;
    Key(EKeys::F8,IE_Released);
    Key(EKeys::NumPadOne,IE_Pressed);
    if(!Hidden(M1)||!Hidden(M2)) return 29;
    Key(EKeys::NumPadOne,IE_Released);
    Key(EKeys::F8,IE_Pressed);
    if(IsOpen()) return 30;
    Key(EKeys::F8,IE_Released);
    PC->bShowMouseCursor=false;
    M1->SetLastRenderTime(World->TimeSeconds);
    Key(EKeys::NumPadOne,IE_Pressed);
    if(Hidden(M1)||Hidden(M2)) return 31;
    Key(EKeys::NumPadOne,IE_Released);
    UE_LOG(LogModHubV6,Display,TEXT("PASS: F8 open/close and NumPadOne on panel and in world, via UPlayerInput"));
    M3->DestroyComponent();
    Hub->ProcessEvent(Hub->FindFunctionChecked(TEXT("PruneTrackedMeshes")),nullptr);
    if(Num(TEXT("TrackedMeshes"))!=2) return 26;
    UE_LOG(LogModHubV6,Display,TEXT("PASS: late controller with disabled PP bootstrap, shared panel, two instances, late arrival, material change, section repair, viewport restoration, reversal, prune"));
    Hub->RemoveFromParent();
    World->DestroyWorld(false);
    GEngine->DestroyWorldContext(World);
    return 0;
}

static int Patch()
{
    FBPContext C;
    auto* Hub=Asset(TEXT("WBP_ModHub"));
    auto* Anim=Asset(TEXT("ABP_ModBridge"));
    auto* Host=Asset(TEXT("BP_ModHubActor"));
    auto* Tab=Asset(TEXT("WBP_ModTabButton"));
    auto* Lib=Asset(TEXT("BFL_ModHub"));
    if(!Hub || !Anim || !Host || !Tab || !Lib || FBlueprintEditorUtils::FindNewVariableIndex(Hub,TEXT("IgnoredAssetPtrs"))==INDEX_NONE ||
        FPackageName::DoesPackageExist(TEXT("/Game/ModHub/Core/BP_ModHubLink"))) {
        UE_LOG(LogModHubV6,Error,TEXT("Expected clean V7 input. Restore the V7 core in the isolated project first."));
        return 1;
    }
    C.EnsureMemberVar(Anim,TEXT("V8Waits"),C.IntType());
    FKismetEditorUtilities::CompileBlueprint(Anim);
    C.EnsureMemberVar(Tab,TEXT("V8Slots"),C.IntType(true));
    C.EnsureMemberVar(Tab,TEXT("V8Complex"),C.BoolType());
    if(!C.CompileBlueprintChecked(Tab)) return 7;
    C.EnsureMemberVar(Hub,TEXT("V8Initialized"),C.BoolType());
    UK2Node_FunctionEntry* Input=nullptr;
    C.GetOrCreateFunctionGraph(Hub,TEXT("V8SyncSlots"),Input);
    if(!Input) return 9;
    Input->CreateUserDefinedPin(TEXT("TargetMesh"),C.ObjectType(USkinnedMeshComponent::StaticClass()),EGPD_Output);
    Input->CreateUserDefinedPin(TEXT("ModIndex"),C.IntType(),EGPD_Output);
    Input->CreateUserDefinedPin(TEXT("Restore"),C.BoolType(),EGPD_Output);
    FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Hub);
    FKismetEditorUtilities::CompileBlueprint(Hub);
    Graph W(C,Hub,TEXT("EventGraph"),144), S(C,Hub,TEXT("ProcessSceneEvents"),149),
          Hot(C,Hub,TEXT("SyncForHotkey"),27), R(C,Hub,TEXT("ReconcileTrackedMeshes"),79),
          A(C,Anim,TEXT("EventGraph"),137), Old(C,Host,TEXT("EventGraph"),29);
    A.Check(16,TEXT("GetAllWidgetsOfClass")); A.Check(34,TEXT("RegisterModFromConfig"));
    W.Check(138,TEXT("GetActorOfClass")); W.Check(89,TEXT("ProcessSceneEvents"));
    S.Check(37,TEXT("ProcessSingleActorForMods")); S.Check(69,TEXT("ProcessSingleActorForMods"));
    S.Check(148,TEXT("ReconcileTrackedMeshes")); Hot.Check(26,TEXT("ReconcileTrackedMeshes"));
    R.Check(76,TEXT("ApplyModStateToSingleMesh")); Old.Check(1,TEXT("GetAllWidgetsOfClass"));
    if (!C.bOk) return 2;
    auto* Link=MakeLink(C);
    if (!Link || !C.bOk) return 3;
    Graph Q(C,Hub,TEXT("ApplyGroupState"),33);
    Graph Full(C,Hub,TEXT("ApplyModStateToSingleMesh"),34), Cycle(C,Hub,TEXT("CycleGroupState"),20),
          Track(C,Hub,TEXT("TrackMeshForMod"),33), Reg(C,Hub,TEXT("RegisterModFromConfig"),162),
          Find(C,Hub,TEXT("HasRenderedPresentalRole"),25), Single(C,Hub,TEXT("ProcessSingleActorForMods"),50),
          Prune(C,Hub,TEXT("PruneTrackedMeshes"),43), Slots(C,Hub,TEXT("V8SyncSlots"),1);
    if(!C.bOk) return 8;
    SyncSlots(Slots,Tab->GeneratedClass,Lib->GeneratedClass);
    CacheSlots(Q,R,Full,Cycle,Track,Tab->GeneratedClass);
    Registry(Reg,Find,Single,Prune);
    Scene(S,W,Hot,R,Old);
    for(const TCHAR* Fn : {TEXT("SyncActorsOfClass"),TEXT("RefreshShowcaseActors"),TEXT("ScanShowcaseActorClass"),TEXT("WatchShowcaseMeshes"),TEXT("RegisterShowcaseMesh")})
    {
        UK2Node_FunctionEntry* Entry=nullptr;
        C.GetOrCreateFunctionGraph(Hub,Fn,Entry);
    }
    Bridge(A,Link->GeneratedClass);
    if (!C.bOk) return 4;
    for(auto* BP:{Host,Hub,Anim,Hub})
        if(!NoScans(C,BP) || !C.CompileBlueprintChecked(BP)) return 5;
    for(auto* BP:{Link,Host,Tab,Hub,Anim})
        if(!C.SaveObjectPackage(BP)) return 6;
    UE_LOG(LogModHubV6,Display,TEXT("V8 compiled and saved. No actor/widget enumeration or pool copies."));
    return 0;
}
}

#include "ModHubV8ConflictGuard.inl"

int32 UModHubV8Commandlet::Main(const FString& Params)
{
    if (FParse::Param(*Params, TEXT("Smoke")))
    {
        int Code = ModHubV8::Smoke(FParse::Param(*Params, TEXT("Perf")));
        if (Code) UE_LOG(LogModHubV6, Error, TEXT("V8 smoke failed at check %d"), Code);
        return Code;
    }
    if (FParse::Param(*Params, TEXT("Guard")))
    {
        return ModHubV8::Conflict::Build();
    }
    return ModHubV8::Patch();
}

