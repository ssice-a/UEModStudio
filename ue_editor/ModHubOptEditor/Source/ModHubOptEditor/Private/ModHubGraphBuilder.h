#pragma once

#include "CoreMinimal.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "Blueprint/UserWidget.h"
#include "Blueprint/WidgetBlueprintLibrary.h"
#include "Components/ActorComponent.h"
#include "Components/MeshComponent.h"
#include "Components/PrimitiveComponent.h"
#include "Components/SceneComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Components/SkinnedMeshComponent.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphNode.h"
#include "EdGraph/EdGraphPin.h"
#include "EdGraphSchema_K2.h"
#include "Engine/Blueprint.h"
#include "Engine/DataAsset.h"
#include "Engine/Level.h"
#include "Engine/LevelStreaming.h"
#include "Engine/PrimaryAssetLabel.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/SkinnedAsset.h"
#include "GameFramework/Actor.h"
#include "GameFramework/Controller.h"
#include "GameFramework/Pawn.h"
#include "GameFramework/PlayerController.h"
#include "InputCoreTypes.h"
#include "K2Node_AddDelegate.h"
#include "K2Node_BreakStruct.h"
#include "K2Node_CallArrayFunction.h"
#include "K2Node_CallFunction.h"
#include "K2Node_ClassDynamicCast.h"
#include "K2Node_CommutativeAssociativeBinaryOperator.h"
#include "K2Node_CustomEvent.h"
#include "K2Node_DynamicCast.h"
#include "K2Node_Event.h"
#include "K2Node_ExecutionSequence.h"
#include "K2Node_FunctionEntry.h"
#include "K2Node_FunctionResult.h"
#include "K2Node_IfThenElse.h"
#include "K2Node_MacroInstance.h"
#include "K2Node_MakeStruct.h"
#include "K2Node_Self.h"
#include "K2Node_SpawnActorFromClass.h"
#include "K2Node_VariableGet.h"
#include "K2Node_VariableSet.h"
#include "Kismet/BlueprintMapLibrary.h"
#include "Kismet/GameplayStatics.h"
#include "Kismet/KismetArrayLibrary.h"
#include "Kismet/KismetMathLibrary.h"
#include "Kismet/KismetStringLibrary.h"
#include "Kismet/KismetSystemLibrary.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "Misc/PackageName.h"
#include "Subsystems/SubsystemBlueprintLibrary.h"
#include "UObject/Package.h"
#include "UObject/SavePackage.h"
#include "WidgetBlueprint.h"

DECLARE_LOG_CATEGORY_EXTERN(LogModHubV6, Log, All);

namespace ModHubV6
{
    struct FBPContext
    {
        bool bOk = true;
        TArray<FString> Errors;
        const UEdGraphSchema_K2* Schema = GetDefault<UEdGraphSchema_K2>();

        bool Fail(const FString& Msg)
        {
            bOk = false;
            Errors.Add(Msg);
            UE_LOG(LogModHubV6, Error, TEXT("%s"), *Msg);
            return false;
        }

        static FEdGraphPinType BoolType(bool bIsArray = false)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Boolean;
            if (bIsArray) T.ContainerType = EPinContainerType::Array;
            return T;
        }

        static FEdGraphPinType IntType(bool bIsArray = false)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Int;
            if (bIsArray) T.ContainerType = EPinContainerType::Array;
            return T;
        }

        static FEdGraphPinType DoubleType()
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Real;
            T.PinSubCategory = UEdGraphSchema_K2::PC_Double;
            return T;
        }

        static FEdGraphPinType NameType()
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Name;
            return T;
        }

        static FEdGraphPinType StringType(bool bIsArray = false)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_String;
            if (bIsArray) T.ContainerType = EPinContainerType::Array;
            return T;
        }

        static FEdGraphPinType ObjectType(UClass* Cls, bool bIsArray = false)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Object;
            T.PinSubCategoryObject = Cls;
            if (bIsArray) T.ContainerType = EPinContainerType::Array;
            return T;
        }

        static FEdGraphPinType ClassType(UClass* BaseCls)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Class;
            T.PinSubCategoryObject = BaseCls;
            return T;
        }

        static FEdGraphPinType StructType(UScriptStruct* Struct, bool bIsArray = false)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Struct;
            T.PinSubCategoryObject = Struct;
            if (bIsArray) T.ContainerType = EPinContainerType::Array;
            return T;
        }

        static FEdGraphPinType StringIntMapType()
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_String;
            T.ContainerType = EPinContainerType::Map;
            T.PinValueType.TerminalCategory = UEdGraphSchema_K2::PC_Int;
            return T;
        }

        static FEdGraphPinType ObjectIntMapType(UClass* KeyCls)
        {
            FEdGraphPinType T;
            T.PinCategory = UEdGraphSchema_K2::PC_Object;
            T.PinSubCategoryObject = KeyCls;
            T.ContainerType = EPinContainerType::Map;
            T.PinValueType.TerminalCategory = UEdGraphSchema_K2::PC_Int;
            return T;
        }

        UEdGraphPin* Pin(UEdGraphNode* Node, FName PinName, EEdGraphPinDirection Dir = EGPD_MAX)
        {
            if (!Node)
            {
                Fail(FString::Printf(TEXT("Null node querying pin '%s'"), *PinName.ToString()));
                return nullptr;
            }
            for (UEdGraphPin* P : Node->Pins)
            {
                if (P && (Dir == EGPD_MAX || P->Direction == Dir) && P->PinName == PinName)
                {
                    return P;
                }
            }
            Fail(FString::Printf(TEXT("Pin '%s' not found on '%s'"), *PinName.ToString(), *Node->GetName()));
            return nullptr;
        }

        UEdGraphPin* PinOptional(UEdGraphNode* Node, FName PinName, EEdGraphPinDirection Dir = EGPD_MAX)
        {
            if (!Node) return nullptr;
            for (UEdGraphPin* P : Node->Pins)
            {
                if (P && (Dir == EGPD_MAX || P->Direction == Dir) && P->PinName == PinName)
                {
                    return P;
                }
            }
            return nullptr;
        }

        UEdGraphPin* PinAny(UEdGraphNode* Node, std::initializer_list<const TCHAR*> Names, EEdGraphPinDirection Dir = EGPD_MAX)
        {
            if (!Node) return nullptr;
            for (const TCHAR* Name : Names)
            {
                if (UEdGraphPin* P = PinOptional(Node, FName(Name), Dir))
                {
                    return P;
                }
            }
            FString Joined;
            for (const TCHAR* Name : Names) { if (!Joined.IsEmpty()) Joined += TEXT("|"); Joined += Name; }
            Fail(FString::Printf(TEXT("None of pins '%s' found on '%s'"), *Joined, *Node->GetName()));
            return nullptr;
        }

        UEdGraphPin* PinPrefix(UEdGraphNode* Node, const TCHAR* Prefix, EEdGraphPinDirection Dir = EGPD_MAX)
        {
            if (!Node)
            {
                Fail(FString::Printf(TEXT("Null node querying prefix '%s'"), Prefix));
                return nullptr;
            }
            for (UEdGraphPin* P : Node->Pins)
            {
                if (P && (Dir == EGPD_MAX || P->Direction == Dir) && P->PinName.ToString().StartsWith(Prefix, ESearchCase::IgnoreCase))
                {
                    return P;
                }
            }
            Fail(FString::Printf(TEXT("Pin prefix '%s' not found on '%s'"), Prefix, *Node->GetName()));
            return nullptr;
        }

        UEdGraphPin* FirstDataPin(UEdGraphNode* Node, EEdGraphPinDirection Dir)
        {
            if (!Node) return nullptr;
            for (UEdGraphPin* P : Node->Pins)
            {
                if (P && P->Direction == Dir && P->PinType.PinCategory != UEdGraphSchema_K2::PC_Exec)
                {
                    return P;
                }
            }
            return nullptr;
        }

        UEdGraphPin* ExecIn(UEdGraphNode* Node) { return PinAny(Node, { TEXT("execute"), TEXT("Exec"), TEXT("Execute") }, EGPD_Input); }
        UEdGraphPin* ExecOut(UEdGraphNode* Node) { return PinAny(Node, { TEXT("then"), TEXT("Exec"), TEXT("Execute") }, EGPD_Output); }

        bool Connect(UEdGraphNode* A, FName PinA, UEdGraphNode* B, FName PinB)
        {
            UEdGraphPin* PA = Pin(A, PinA, EGPD_Output);
            UEdGraphPin* PB = Pin(B, PinB, EGPD_Input);
            if (!PA || !PB) return false;
            if (!Schema->TryCreateConnection(PA, PB))
            {
                return Fail(FString::Printf(TEXT("TryCreateConnection failed: %s.%s -> %s.%s"),
                    *A->GetName(), *PinA.ToString(), *B->GetName(), *PinB.ToString()));
            }
            return true;
        }

        bool ConnectPins(UEdGraphPin* OutPin, UEdGraphPin* InPin)
        {
            if (!OutPin || !InPin) return Fail(TEXT("ConnectPins called with null pin"));
            if (!Schema->TryCreateConnection(OutPin, InPin))
            {
                return Fail(FString::Printf(TEXT("TryCreateConnection failed: %s -> %s"),
                    *OutPin->PinName.ToString(), *InPin->PinName.ToString()));
            }
            return true;
        }

        bool ConnectExec(UEdGraphNode* A, FName OutExecPinName, UEdGraphNode* B)
        {
            UEdGraphPin* PA = Pin(A, OutExecPinName, EGPD_Output);
            UEdGraphPin* PB = ExecIn(B);
            return ConnectPins(PA, PB);
        }

        bool ConnectThen(UEdGraphNode* A, UEdGraphNode* B)
        {
            UEdGraphPin* PA = ExecOut(A);
            UEdGraphPin* PB = ExecIn(B);
            return ConnectPins(PA, PB);
        }

        void SetDef(UEdGraphNode* Node, FName PinName, const FString& Val)
        {
            if (UEdGraphPin* P = Pin(Node, PinName, EGPD_Input))
            {
                Schema->TrySetDefaultValue(*P, Val);
            }
        }

        void SetDefObj(UEdGraphNode* Node, FName PinName, UObject* Obj)
        {
            if (UEdGraphPin* P = Pin(Node, PinName, EGPD_Input))
            {
                Schema->TrySetDefaultObject(*P, Obj);
            }
        }

        UEdGraph* FindGraph(UBlueprint* BP, const FString& Name)
        {
            if (!BP) return nullptr;
            TArray<UEdGraph*> All;
            BP->GetAllGraphs(All);
            for (UEdGraph* G : All)
            {
                if (G && G->GetName().Equals(Name, ESearchCase::IgnoreCase)) return G;
            }
            return nullptr;
        }

        bool EnsureMemberVar(UBlueprint* BP, FName VarName, const FEdGraphPinType& VarType, const FString& DefVal = FString())
        {
            if (!BP) return false;
            if (FBlueprintEditorUtils::FindNewVariableIndex(BP, VarName) != INDEX_NONE)
            {
                return true;
            }
            if (!FBlueprintEditorUtils::AddMemberVariable(BP, VarName, VarType, DefVal))
            {
                return Fail(FString::Printf(TEXT("AddMemberVariable failed for %s on %s"), *VarName.ToString(), *BP->GetName()));
            }
            return true;
        }

        bool AddLocalVar(UBlueprint* BP, UEdGraph* Graph, FName VarName, const FEdGraphPinType& VarType, const FString& DefVal = FString())
        {
            if (!BP || !Graph) return false;
            if (!FBlueprintEditorUtils::AddLocalVariable(BP, Graph, VarName, VarType, DefVal))
            {
                return Fail(FString::Printf(TEXT("AddLocalVariable failed for %s in %s"), *VarName.ToString(), *Graph->GetName()));
            }
            return true;
        }

        bool ClearFunctionBody(UEdGraph* Graph, UK2Node_FunctionEntry*& OutEntry, UK2Node_FunctionResult*& OutResult)
        {
            OutEntry = nullptr;
            OutResult = nullptr;
            if (!Graph) return Fail(TEXT("ClearFunctionBody: null graph"));

            TArray<UEdGraphNode*> ToRemove;
            for (UEdGraphNode* Node : Graph->Nodes)
            {
                if (!Node) continue;
                if (!OutEntry)
                {
                    if (UK2Node_FunctionEntry* E = Cast<UK2Node_FunctionEntry>(Node))
                    {
                        OutEntry = E;
                        OutEntry->LocalVariables.Reset();
                        for (UEdGraphPin* P : OutEntry->Pins) { if (P) P->BreakAllPinLinks(); }
                        continue;
                    }
                }
                if (!OutResult)
                {
                    if (UK2Node_FunctionResult* R = Cast<UK2Node_FunctionResult>(Node))
                    {
                        OutResult = R;
                        for (UEdGraphPin* P : OutResult->Pins) { if (P) P->BreakAllPinLinks(); }
                        continue;
                    }
                }
                ToRemove.Add(Node);
            }
            for (UEdGraphNode* N : ToRemove)
            {
                N->BreakAllNodeLinks();
                Graph->RemoveNode(N);
            }
            if (!OutEntry)
            {
                return Fail(FString::Printf(TEXT("No FunctionEntry found in '%s'"), *Graph->GetName()));
            }
            return true;
        }

        UEdGraph* GetOrCreateFunctionGraph(UBlueprint* BP, FName FuncName, UK2Node_FunctionEntry*& OutEntry)
        {
            if (UEdGraph* Existing = FindGraph(BP, FuncName.ToString()))
            {
                UK2Node_FunctionResult* DummyRes = nullptr;
                ClearFunctionBody(Existing, OutEntry, DummyRes);
                return Existing;
            }
            UEdGraph* NewG = FBlueprintEditorUtils::CreateNewGraph(BP, FuncName, UEdGraph::StaticClass(), UEdGraphSchema_K2::StaticClass());
            if (!NewG)
            {
                Fail(FString::Printf(TEXT("CreateNewGraph failed: %s"), *FuncName.ToString()));
                return nullptr;
            }
            FBlueprintEditorUtils::AddFunctionGraph(BP, NewG, true, static_cast<UFunction*>(nullptr));
            OutEntry = nullptr;
            for (UEdGraphNode* N : NewG->Nodes)
            {
                if (UK2Node_FunctionEntry* E = Cast<UK2Node_FunctionEntry>(N)) { OutEntry = E; break; }
            }
            if (!OutEntry)
            {
                Fail(FString::Printf(TEXT("New function graph '%s' has no FunctionEntry"), *FuncName.ToString()));
                return nullptr;
            }
            return NewG;
        }

        template <typename TNode>
        TNode* SpawnNode(UEdGraph* Graph, FVector2D Pos)
        {
            TNode* Node = NewObject<TNode>(Graph);
            Node->NodePosX = FMath::RoundToInt(Pos.X);
            Node->NodePosY = FMath::RoundToInt(Pos.Y);
            Graph->AddNode(Node, false, false);
            Node->CreateNewGuid();
            return Node;
        }

        UK2Node_CallFunction* MakeCall(UEdGraph* Graph, UClass* OwnerClass, FName FuncName, FVector2D Pos)
        {
            UFunction* Fn = OwnerClass ? OwnerClass->FindFunctionByName(FuncName) : nullptr;
            if (!Fn)
            {
                Fail(FString::Printf(TEXT("Function '%s::%s' not found"), OwnerClass ? *OwnerClass->GetName() : TEXT("null"), *FuncName.ToString()));
                return nullptr;
            }
            UK2Node_CallFunction* N = SpawnNode<UK2Node_CallFunction>(Graph, Pos);
            N->SetFromFunction(Fn);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_CallFunction* MakeSelfCall(UEdGraph* Graph, FName FuncName, FVector2D Pos)
        {
            UK2Node_CallFunction* N = SpawnNode<UK2Node_CallFunction>(Graph, Pos);
            N->FunctionReference.SetSelfMember(FuncName);
            N->AllocateDefaultPins();
            if (N->Pins.Num() == 0)
            {
                Fail(FString::Printf(TEXT("Self function '%s' allocated 0 pins in '%s'"), *FuncName.ToString(), *Graph->GetName()));
            }
            return N;
        }

        UK2Node_CallArrayFunction* MakeArrayCall(UEdGraph* Graph, FName FuncName, FVector2D Pos)
        {
            UFunction* Fn = UKismetArrayLibrary::StaticClass()->FindFunctionByName(FuncName);
            if (!Fn)
            {
                Fail(FString::Printf(TEXT("Array function '%s' not found"), *FuncName.ToString()));
                return nullptr;
            }
            UK2Node_CallArrayFunction* N = SpawnNode<UK2Node_CallArrayFunction>(Graph, Pos);
            N->SetFromFunction(Fn);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_CallFunction* MakeMapCall(UEdGraph* Graph, FName FuncName, FVector2D Pos)
        {
            return MakeCall(Graph, UBlueprintMapLibrary::StaticClass(), FuncName, Pos);
        }

        UK2Node_CommutativeAssociativeBinaryOperator* MakeBoolOp(UEdGraph* Graph, FName FuncName, int32 NumInputs, FVector2D Pos)
        {
            UFunction* Fn = UKismetMathLibrary::StaticClass()->FindFunctionByName(FuncName);
            if (!Fn)
            {
                Fail(FString::Printf(TEXT("BoolOp '%s' not found"), *FuncName.ToString()));
                return nullptr;
            }
            UK2Node_CommutativeAssociativeBinaryOperator* N = SpawnNode<UK2Node_CommutativeAssociativeBinaryOperator>(Graph, Pos);
            N->SetFromFunction(Fn);
            N->AllocateDefaultPins();
            for (int32 i = 2; i < NumInputs; ++i)
            {
                N->AddInputPin();
            }
            return N;
        }

        UK2Node_VariableGet* MakeSelfVarGet(UEdGraph* Graph, FName VarName, FVector2D Pos)
        {
            UK2Node_VariableGet* N = SpawnNode<UK2Node_VariableGet>(Graph, Pos);
            N->VariableReference.SetSelfMember(VarName);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_VariableSet* MakeSelfVarSet(UEdGraph* Graph, FName VarName, FVector2D Pos)
        {
            UK2Node_VariableSet* N = SpawnNode<UK2Node_VariableSet>(Graph, Pos);
            N->VariableReference.SetSelfMember(VarName);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_VariableGet* MakeExtVarGet(UEdGraph* Graph, UClass* OwnerClass, FName VarName, FVector2D Pos)
        {
            UK2Node_VariableGet* N = SpawnNode<UK2Node_VariableGet>(Graph, Pos);
            N->VariableReference.SetExternalMember(VarName, OwnerClass);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_VariableSet* MakeExtVarSet(UEdGraph* Graph, UClass* OwnerClass, FName VarName, FVector2D Pos)
        {
            UK2Node_VariableSet* N = SpawnNode<UK2Node_VariableSet>(Graph, Pos);
            N->VariableReference.SetExternalMember(VarName, OwnerClass);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_VariableGet* MakeLocalVarGet(UEdGraph* Graph, UBlueprint* BP, FName VarName, FVector2D Pos)
        {
            FGuid G = FBlueprintEditorUtils::FindLocalVariableGuidByName(BP, Graph, VarName);
            if (!G.IsValid())
            {
                Fail(FString::Printf(TEXT("LocalVarGet '%s' GUID invalid in %s"), *VarName.ToString(), *Graph->GetName()));
                return nullptr;
            }
            UK2Node_VariableGet* N = SpawnNode<UK2Node_VariableGet>(Graph, Pos);
            N->VariableReference.SetLocalMember(VarName, Graph->GetName(), G);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_VariableSet* MakeLocalVarSet(UEdGraph* Graph, UBlueprint* BP, FName VarName, FVector2D Pos)
        {
            FGuid G = FBlueprintEditorUtils::FindLocalVariableGuidByName(BP, Graph, VarName);
            if (!G.IsValid())
            {
                Fail(FString::Printf(TEXT("LocalVarSet '%s' GUID invalid in %s"), *VarName.ToString(), *Graph->GetName()));
                return nullptr;
            }
            UK2Node_VariableSet* N = SpawnNode<UK2Node_VariableSet>(Graph, Pos);
            N->VariableReference.SetLocalMember(VarName, Graph->GetName(), G);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_IfThenElse* MakeBranch(UEdGraph* Graph, FVector2D Pos)
        {
            UK2Node_IfThenElse* N = SpawnNode<UK2Node_IfThenElse>(Graph, Pos);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_ExecutionSequence* MakeSequence(UEdGraph* Graph, int32 NumOutputs, FVector2D Pos)
        {
            UK2Node_ExecutionSequence* N = SpawnNode<UK2Node_ExecutionSequence>(Graph, Pos);
            N->AllocateDefaultPins();
            while (N->Pins.Num() - 1 < NumOutputs)
            {
                N->AddInputPin();
            }
            return N;
        }

        UK2Node_DynamicCast* MakeCast(UEdGraph* Graph, UClass* TargetClass, FVector2D Pos, bool bPure = false)
        {
            UK2Node_DynamicCast* N = SpawnNode<UK2Node_DynamicCast>(Graph, Pos);
            N->TargetType = TargetClass;
            N->SetPurity(bPure);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_ClassDynamicCast* MakeClassCast(UEdGraph* Graph, UClass* TargetClass, FVector2D Pos)
        {
            UK2Node_ClassDynamicCast* N = SpawnNode<UK2Node_ClassDynamicCast>(Graph, Pos);
            N->TargetType = TargetClass;
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_BreakStruct* MakeBreakStruct(UEdGraph* Graph, UScriptStruct* Struct, FVector2D Pos)
        {
            UK2Node_BreakStruct* N = SpawnNode<UK2Node_BreakStruct>(Graph, Pos);
            N->StructType = Struct;
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_MakeStruct* MakeMakeStruct(UEdGraph* Graph, UScriptStruct* Struct, FVector2D Pos)
        {
            UK2Node_MakeStruct* N = SpawnNode<UK2Node_MakeStruct>(Graph, Pos);
            N->StructType = Struct;
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_Self* MakeSelf(UEdGraph* Graph, FVector2D Pos)
        {
            UK2Node_Self* N = SpawnNode<UK2Node_Self>(Graph, Pos);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_MacroInstance* MakeMacro(UEdGraph* Graph, const TCHAR* MacroName, FVector2D Pos)
        {
            const FString Path = FString::Printf(TEXT("/Engine/EditorBlueprintResources/StandardMacros.StandardMacros:%s"), MacroName);
            UEdGraph* MacroG = LoadObject<UEdGraph>(nullptr, *Path);
            if (!MacroG)
            {
                Fail(FString::Printf(TEXT("Failed to load macro '%s'"), *Path));
                return nullptr;
            }
            UK2Node_MacroInstance* N = SpawnNode<UK2Node_MacroInstance>(Graph, Pos);
            N->SetMacroGraph(MacroG);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_SpawnActorFromClass* MakeSpawnActor(UEdGraph* Graph, FVector2D Pos)
        {
            UK2Node_SpawnActorFromClass* N = SpawnNode<UK2Node_SpawnActorFromClass>(Graph, Pos);
            N->AllocateDefaultPins();
            return N;
        }

        UK2Node_Event* MakeReceiveEvent(UEdGraph* Graph, UClass* EventOwnerClass, FName EventName, FVector2D Pos)
        {
            UK2Node_Event* N = SpawnNode<UK2Node_Event>(Graph, Pos);
            N->EventReference.SetExternalMember(EventName, EventOwnerClass);
            N->bOverrideFunction = true;
            N->AllocateDefaultPins();
            return N;
        }

        bool CompileBlueprintChecked(UBlueprint* BP)
        {
            if (!BP) return Fail(TEXT("CompileBlueprintChecked: null BP"));
            FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(BP);
            FKismetEditorUtilities::CompileBlueprint(BP, EBlueprintCompileOptions::SkipGarbageCollection);

            int32 NumErr = 0;
            int32 NumWarn = 0;
            TArray<UEdGraph*> AllGraphs;
            BP->GetAllGraphs(AllGraphs);
            for (UEdGraph* G : AllGraphs)
            {
                if (!G) continue;
                for (UEdGraphNode* Node : G->Nodes)
                {
                    if (Node && Node->bHasCompilerMessage)
                    {
                        if (Node->ErrorType <= EMessageSeverity::Error)
                        {
                            ++NumErr;
                            UE_LOG(LogModHubV6, Error, TEXT("[%s/%s] %s: %s"),
                                *BP->GetName(), *G->GetName(), *Node->GetName(), *Node->ErrorMsg);
                        }
                        else if (Node->ErrorType == EMessageSeverity::Warning || Node->ErrorType == EMessageSeverity::PerformanceWarning)
                        {
                            ++NumWarn;
                            UE_LOG(LogModHubV6, Warning, TEXT("[%s/%s] %s: %s"),
                                *BP->GetName(), *G->GetName(), *Node->GetName(), *Node->ErrorMsg);
                        }
                    }
                }
            }

            if (BP->Status != BS_UpToDate || NumErr > 0 || NumWarn > 0)
            {
                return Fail(FString::Printf(TEXT("%s compile status=%d errors=%d warnings=%d"),
                    *BP->GetName(), (int32)BP->Status, NumErr, NumWarn));
            }
            UE_LOG(LogModHubV6, Display, TEXT("Compiled %s cleanly (0 errors, 0 warnings)"), *BP->GetName());
            return true;
        }

        bool SaveObjectPackage(UObject* AssetObj)
        {
            if (!AssetObj) return false;
            UPackage* Pkg = AssetObj->GetOutermost();
            if (!Pkg) return false;
            FString FileName;
            if (!FPackageName::TryConvertLongPackageNameToFilename(Pkg->GetName(), FileName, FPackageName::GetAssetPackageExtension()))
            {
                return Fail(FString::Printf(TEXT("Cannot resolve filename for %s"), *Pkg->GetName()));
            }
            FSavePackageArgs Args;
            Args.TopLevelFlags = RF_Public | RF_Standalone;
            Args.SaveFlags = SAVE_NoError;
            if (!UPackage::SavePackage(Pkg, AssetObj, *FileName, Args))
            {
                return Fail(FString::Printf(TEXT("Failed saving %s -> %s"), *AssetObj->GetName(), *FileName));
            }
            UE_LOG(LogModHubV6, Display, TEXT("Saved %s -> %s"), *AssetObj->GetName(), *FileName);
            return true;
        }
    };
}
