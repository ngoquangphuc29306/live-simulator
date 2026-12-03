import { LoginRequest,UserLocal,RegisterUser } from "@/types/auth/user";
import axios from "axios";
import rootApi from "../../rootApi";

// Login
type DemoProfile = "boutique" | "buyer";

export const loginApi = async (request: LoginRequest | DemoProfile) => {
  const response = typeof request === "string"
    ? await axios.post("/authentication/quick-login", { profile: request })
    : await rootApi.post("auth/login", request);
  const data = response.data?.data;
 
  if (data && data.token && data.account) {
    const userData: UserLocal = {
      id: data.account.id,
      username: data.account.username,
      role: data.account.role,
      isActive: data.account.isActive,
      isVerified: data.account.isVerified,
      shopId: data.account.shopId || null,
      avatarURL: data.account.avatarURL,
      fullname: data.account.fullname,
      phoneNumber: data.account.phoneNumber,
      email: data.account.email,
    };

    localStorage.setItem("token", data.token);
    localStorage.setItem("refreshToken", data.refreshToken);
    localStorage.setItem("userData", JSON.stringify(userData));
  }
  return response;
};
//Get user login
export const getMe = async () => {
  try {
    const response = await rootApi.get("auth/me");
    return response.data.data;
  } catch (error) {
    throw error;
  }
};
// VerifyOtps
export const verifyOtps = async (otpCode: string,accountId:string) => {
  try {
    const response = await rootApi.post("auth/verify-otp", {
      accountId:accountId,
      otp: otpCode,
    });

    console.log("Fetching OTP succsess:", response.data);
    return response.data;
  } catch (error) {
    console.error("Error fetching:", error);
    throw error;
  }
};
// Resend VerifyOtps

export const ReSendOtp = async (accountId:string) => {
  try {
    const response = await rootApi.post("auth/resend-otp", {
      accountId:accountId,
    
    });

    console.log("Fetching  ReSend OTP succsess:", response.data);
    return response.data;
  } catch (error) {
    console.error("Error fetching:", error);
    throw error;
  }
};
// Register
export const register = async (request: RegisterUser) => {
  try {
    const response = await rootApi.post("auth/register", request);
    console.log("Register succses:", response.data);
    return response.data;
  } catch (error) {
    console.error("Fairl fetching :", error);
    throw error;
  }
};
//Refresh-token

export const refreshToken = async () => {
  const refresh = localStorage.getItem("refreshToken");
  try {

    if (!refresh) throw new Error("No refresh token");
    
    const response = await rootApi.post("auth/refresh-token", {
      refreshToken: refresh,
    });
    if (localStorage.getItem("refreshToken") !== refresh) throw new Error("Phiên đăng nhập đã thay đổi");

    const data = response.data?.data;
 
    if (data && data.token && data.account) {
      const userData: UserLocal = {      
        id: data.account.id,
        username: data.account.username,
        role: data.account.role,
        isActive: data.account.isActive,
        isVerified: data.account.isVerified,
        shopId: data.account.shopId || null,
        avatarURL: data.account.avatarURL,
        fullname: data.account.fullname,
        phoneNumber: data.account.phoneNumber,
        email: data.account.email,
      };
      
      localStorage.setItem("refreshToken", data.refreshToken);
      localStorage.setItem("token", data.token);
      localStorage.setItem("userData", JSON.stringify(userData));
    }
    
    return response;
  } catch (error) {
    if (localStorage.getItem("refreshToken") !== refresh) throw error;
    localStorage.removeItem("token");
    localStorage.removeItem("refreshToken");
    localStorage.removeItem("userData");
    throw error; 
  }
};