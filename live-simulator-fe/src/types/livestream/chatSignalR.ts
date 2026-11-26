export interface ChatSignalR {
id:string;
livestreamId:string;
senderId:string;
senderName:string;
senderType:string;
message:string;
messageType:number;
replyToMessageId:string;
isModerated:boolean;
sentAt:Date;
createdAt:Date;
senderAvatarUrl:string;
replyToMessage:string;
replyToSenderName:string


}
export interface SendChatSignalR {

livestreamId:string;
message:string;
messageType:number,
replyToMessageId:string|null,

}
