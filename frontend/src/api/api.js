import axios from "axios";

const API = axios.create({
  baseURL: "https://trackmateapi.supermia.ai",
});

API.interceptors.request.use((config) => {
  const token = localStorage.getItem("trackmate_token");

  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }

  return config;
});

export default API;
